"""ExeSender: the real arm through Sam's exe (one run per step, his start/end-point JSON) with a virtual twin running beside it. The exe here is a fake."""
import json
import os
import sys
import tempfile
import threading
import time
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "dashboard"))
import lowlevel as LL  # noqa: E402


def step(x, y, z, a=0.0, speed=30.0, action=None):
    return {"x": x, "y": y, "z": z, "angle": a, "speed": speed, "action": action, "label": "t"}


HOME = {"x": 0.0, "y": 250.0, "z": 200.0, "angle": 0.0}


class FakeTwin:
    def __init__(self):
        self.ran, self.stopped = [], False

    def run(self, steps, job="", on_step=None):
        self.ran.extend(steps)

    def stop(self):
        self.stopped = True


class Recorder:
    """A fake exe runner: remembers every JSON it was given. Sam's V2 reads standard input: the JSON, then the baud rate, then the port."""
    def __init__(self, code=0, out="", delay=0.0):
        self.calls, self.code, self.out, self.delay = [], code, out, delay

    def __call__(self, argv, timeout_s, stopped, stdin_text=None):
        msg, end = json.JSONDecoder().raw_decode(stdin_text)
        baud, port = stdin_text[end:].split()
        self.calls.append((argv, msg, baud, port))
        end = time.time() + self.delay
        while time.time() < end and not stopped():
            time.sleep(0.01)
        return self.code, self.out


def sender(runner, twin=None, **kw):
    return LL.ExeSender(["sam.exe"], lambda: dict(HOME), twin=twin, baud=115200, port="COM5", runner=runner, **kw)


class ExeSenderTests(unittest.TestCase):
    def test_each_step_is_one_run_of_the_exe_with_his_start_end_json_then_baud_and_port_on_standard_input(self):
        r = Recorder()
        s = sender(r)
        done = []
        s.run([step(10, 250, 200, 0), step(10, 250, 150, -90, speed=10)], "j", lambda i, st: done.append(i))
        self.assertEqual(done, [0, 1])
        argv, msg, baud, port = r.calls[0]
        self.assertEqual((argv, baud, port), (["sam.exe"], "115200", "COM5"))
        self.assertEqual(msg["StartPoint"], {"x": 0.0, "y": 250.0, "z": 200.0, "toolDegrees": 0.0})
        self.assertEqual(msg["EndPoint"], {"x": 10, "y": 250, "z": 200, "toolDegrees": 0.0})
        self.assertEqual(r.calls[1][1]["StartPoint"], {"x": 10, "y": 250, "z": 200, "toolDegrees": 0.0})      # each move starts where the last one ended
        self.assertEqual((r.calls[1][1]["EndPoint"]["toolDegrees"], r.calls[1][1]["speed"]), (-90, 10))
        self.assertEqual(sorted(msg), ["AngleLimits", "EndPoint", "SamplesPerMM", "StartPoint", "Tool", "speed"])
        self.assertEqual(msg["Tool"], 0)
        self.assertEqual(msg["AngleLimits"]["S3"], {"Min": 0, "Max": 180})

    def test_a_move_to_where_the_arm_is_believed_to_be_is_skipped_unless_forced(self):
        r = Recorder()
        sender(r).run([step(0, 250, 200)], "j")                                       # HOME is (0, 250, 200): no move, no exe run
        self.assertEqual(len(r.calls), 0)
        r = Recorder()
        sender(r).run([dict(step(0, 250, 200), force=True), step(0, 250, 200)], "j")   # forced: sent once; the next identical step is still skipped
        self.assertEqual(len(r.calls), 1)
        self.assertEqual(r.calls[0][1]["StartPoint"], r.calls[0][1]["EndPoint"])

    def test_the_temp_file_is_removed_afterwards(self):
        paths = []

        def runner(argv, t, stopped, stdin_text=None):
            paths.append(argv[1])
            return 0, ""
        LL.ExeSender(["sam.exe", "{json_file}"], lambda: dict(HOME), runner=runner).run([step(10, 250, 200)], "j")
        self.assertFalse(os.path.exists(paths[0]))

    def test_the_twin_runs_the_same_steps(self):
        twin = FakeTwin()
        sender(Recorder(), twin).run([step(10, 250, 200), step(10, 250, 150)], "j")
        self.assertEqual([(t["x"], t["z"]) for t in twin.ran], [(10, 200), (10, 150)])

    def test_the_magnet_goes_in_as_Tool_0_or_1_and_a_grab_in_place_is_still_a_run(self):
        r = Recorder()
        sender(r).run([step(10, 250, 200), step(10, 250, 150), step(10, 250, 150, action="grab"), step(10, 250, 200), step(10, 250, 150), step(10, 250, 150, action="release")], "j")
        self.assertEqual([c[1]["Tool"] for c in r.calls], [0, 0, 1, 1, 1, 0])

    def test_a_failing_exe_ends_the_run_with_its_output_and_stops_the_twin(self):
        twin = FakeTwin()
        with self.assertRaises(LL.BackendError) as cm:
            sender(Recorder(code=2, out="could not open COM5"), twin).run([step(10, 250, 200)], "j")
        self.assertEqual(cm.exception.code, "EXE_FAILED")
        self.assertIn("COM5", cm.exception.detail)
        self.assertTrue(twin.stopped)

    def test_a_timeout_is_a_soft_not_reached(self):
        with self.assertRaises(LL.BackendError) as cm:
            sender(lambda argv, t, stopped, stdin_text=None: (None, "")).run([step(10, 250, 200)], "j")
        self.assertEqual(cm.exception.code, "NOT_REACHED")

    def test_a_missing_exe_says_so(self):
        def runner(argv, t, stopped, stdin_text=None):
            raise FileNotFoundError(argv[0])
        with self.assertRaises(LL.BackendError) as cm:
            sender(runner).run([step(10, 250, 200)], "j")
        self.assertEqual(cm.exception.code, "EXE_MISSING")

    def test_stop_ends_the_run_and_the_twin(self):
        twin = FakeTwin()
        s = sender(Recorder(delay=5.0), twin)
        got = []
        t = threading.Thread(target=lambda: got.append(self._catch(s)), daemon=True)
        t.start()
        time.sleep(0.2)
        s.stop()
        t.join(5)
        self.assertEqual(got[0].code, "STOPPED")
        self.assertTrue(twin.stopped)

    def _catch(self, s):
        try:
            s.run([step(10, 250, 200)], "j")
        except LL.BackendError as e:
            return e

    def test_the_real_process_runner_feeds_the_exe_its_json_baud_and_port_on_standard_input(self):
        with tempfile.TemporaryDirectory() as d:
            fake = os.path.join(d, "fake_exe.py")
            out = os.path.join(d, "seen.json")
            with open(fake, "w") as f:
                f.write("import json,sys\nt=sys.stdin.read()\nj,e=json.JSONDecoder().raw_decode(t)\nb,p=t[e:].split()\njson.dump([j['EndPoint']['x'],b,p,len(sys.argv)],open(%r,'w'))\n" % out)
            s = LL.ExeSender([sys.executable, fake], lambda: dict(HOME), baud=9600, port="COM7")
            s.run([step(42, 250, 200)], "j")
            with open(out) as f:
                self.assertEqual(json.load(f), [42, "9600", "COM7", 1])
            bad = os.path.join(d, "bad.py")
            with open(bad, "w") as f:
                f.write("import sys\nprint('port busy')\nsys.exit(3)\n")
            with self.assertRaises(LL.BackendError) as cm:
                LL.ExeSender([sys.executable, bad], lambda: dict(HOME)).run([step(42, 250, 200)], "j")
            self.assertEqual(cm.exception.code, "EXE_FAILED")
            self.assertIn("port busy", cm.exception.detail)

    def test_stdin_mode_feeds_the_real_exes_input_json_then_baud_then_port(self):
        """Sam's real exe (main.cpp) reads one JSON value, then the baud rate, then the port, all from stdin; it takes no arguments."""
        with tempfile.TemporaryDirectory() as d:
            fake = os.path.join(d, "stdin_exe.py")
            out = os.path.join(d, "seen.json")
            with open(fake, "w") as f:
                f.write("import json,sys\nlines=sys.stdin.read().split('\\n')\nj=json.loads(lines[0])\n"
                        "json.dump([j['EndPoint']['x'],j['AngleLimits']['S1'],lines[1],lines[2],sys.argv[1:]],open(%r,'w'))\n" % out)
            s = LL.ExeSender([sys.executable, fake], lambda: dict(HOME), baud=115200, port="COM5", stdin="{json}\n{baud}\n{port}\n")
            s.run([step(42, 250, 200)], "j")
            with open(out) as f:
                self.assertEqual(json.load(f), [42, {"Min": 0, "Max": 180}, "115200", "COM5", []])

    def test_server_exe_mode_builds_a_front_door_whose_state_is_the_twins(self):
        import server
        saved = dict(server._front)
        self.addCleanup(lambda: server._front.update(saved))
        server._front["door"], server._front["mode"] = server.make_front("exe", exe={"cmd": ["x", "{json_file}"], "port": "COM1"}), "exe"
        code, out = server._door("GET", "/arm/state")
        self.assertEqual((code, out["sender"]), (200, "exe"))

    def test_the_stand_in_exe_accepts_a_good_move_and_fails_an_unreachable_one_like_the_real_one_should(self):
        fake = os.path.join(ROOT, "tools", "fake_sam_exe.py")
        cmd = [sys.executable, fake, "--speedup", "100"]
        done = []
        LL.ExeSender(cmd, lambda: dict(HOME), port="COM5").run([step(20, 250, 200)], "j", lambda i, st: done.append(i))
        self.assertEqual(done, [0])
        with self.assertRaises(LL.BackendError) as cm:
            LL.ExeSender(cmd, lambda: dict(HOME), port="COM5").run([step(900, 900, 900)], "j")
        self.assertEqual(cm.exception.code, "EXE_FAILED")
        self.assertIn("out of reach", cm.exception.detail)
        with self.assertRaises(LL.BackendError) as cm:                          # a port that cannot be opened
            LL.ExeSender(cmd + ["--fail-port", "COM9"], lambda: dict(HOME), port="COM9").run([step(20, 250, 200)], "j")
        self.assertIn("COM9", cm.exception.detail)

    def test_the_stand_in_rejects_what_sams_code_rejects_all_zero_limits_and_input_given_as_arguments(self):
        fake = os.path.join(ROOT, "tools", "fake_sam_exe.py")
        import subprocess
        msg = {"StartPoint": {"x": 0, "y": 250, "z": 200, "toolDegrees": 0}, "EndPoint": {"x": 10, "y": 250, "z": 200, "toolDegrees": 0}, "speed": 30, "SamplesPerMM": 1000}

        def run(text, *args):
            return subprocess.run([sys.executable, fake, "--speedup", "1000"] + list(args), input=text, capture_output=True, text=True)
        self.assertEqual(run(json.dumps(msg) + "\n115200\nCOM5\n").returncode, 0)
        zero = dict(msg, AngleLimits={j: {"Min": 0, "Max": 0} for j in ("S1", "S2", "S3", "S4")})
        r = run(json.dumps(zero) + "\n115200\nCOM5\n")
        self.assertEqual(r.returncode, 2)
        self.assertIn("configured limits", r.stdout)
        ok = dict(msg, AngleLimits={j: {"Min": 0, "Max": 180} for j in ("S1", "S2", "S3", "S4")})
        self.assertEqual(run(json.dumps(ok) + "\n115200\nCOM5\n").returncode, 0)
        self.assertEqual(run("").returncode, 2)                                  # nothing on standard input


if __name__ == "__main__":
    unittest.main()
