#!/usr/bin/env python3
"""Robot arm hub: the local dashboard and its control API (Python standard library; standard library only).

    python dashboard/hub.py [--port 8765] [--server http://127.0.0.1:8000] [--no-open] [--send-speed]

Serves the dashboard at http://127.0.0.1:8765 and gives it one place to
  - watch live controller packets (from the local server's /stream),
  - start/stop the local server and the pygame controller GUI,
  - show git status, and
  - switch the whole output between SAFE (nothing reaches the arm) and ARMED.

SAFE is the default. While SAFE the hub sends nothing over USB, ignores browser input, and tells the local
server to pause forwarding to the next server. ARMED reverts to SAFE by itself if no dashboard is open.
The hub only listens on 127.0.0.1 and rejects cross-origin requests.
"""
import argparse
import collections
import hmac
import json
import math
import mimetypes
import os
import queue
import re
import secrets
import socket
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
STATIC = HERE / "static"
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(HERE))
BUTTON_ORDER = ("a", "b", "x", "y", "lb", "rb", "back", "start", "ls", "rs")
from sim.armsim import ArmSim, STALE_S, internal_from_wire, wire_from_internal, inverse_kin, forward_kin  # noqa: E402
from stamp import code_stamp  # noqa: E402
from sim.workcell import Workcell  # noqa: E402
import sim.sequences as SEQ  # noqa: E402
import agent as AGENT  # noqa: E402
import preflight as PRE  # noqa: E402

IS_WIN = sys.platform == "win32"
NOWIN = subprocess.CREATE_NO_WINDOW if IS_WIN else 0
CTYPES = {".html": "text/html; charset=utf-8", ".css": "text/css; charset=utf-8",
          ".js": "text/javascript; charset=utf-8", ".svg": "image/svg+xml", ".json": "application/json"}
AXES = ("lx", "ly", "rx", "ry")
TRIGGERS = ("lt", "rt")
DEADMAN_S = 15.0          # ARMED drops back to SAFE if no dashboard has been connected this long
IDLE_WIRE = {"LSX": 0.0, "LSY": 0.0, "RSX": 0.0, "RSY": 0.0, "A": False, "B": False, "X": False, "Y": False}
NEUTRAL = {"lx": 0.0, "ly": 0.0, "rx": 0.0, "ry": 0.0, "lt": 0.0, "rt": 0.0,
           "buttons": {k: False for k in BUTTON_ORDER}, "dpad": [0, 0]}


def clean_state(d):
    """Validate and normalise a controller state posted by the browser. Raises ValueError."""
    if not isinstance(d, dict):
        raise ValueError("state must be an object")
    out = {}
    for k in AXES:
        out[k] = round(max(-1.0, min(1.0, float(d.get(k, 0)))), 3)
    for k in TRIGGERS:
        out[k] = round(max(0.0, min(1.0, float(d.get(k, 0)))), 3)
    b = d.get("buttons") or {}
    out["buttons"] = {k: bool(b.get(k, False)) for k in BUTTON_ORDER}
    dp = d.get("dpad") or [0, 0]
    out["dpad"] = [max(-1, min(1, int(dp[0]))), max(-1, min(1, int(dp[1])))]
    return out


def describe(prev, cur):
    if prev is None:
        return ["first packet"]
    out = []
    for k in AXES + TRIGGERS:
        if abs(cur.get(k, 0) - prev.get(k, 0)) >= 0.01:
            out.append(f"{k.upper()} {cur[k]:+.2f}")
    for k, v in (cur.get("buttons") or {}).items():
        if v != (prev.get("buttons") or {}).get(k):
            out.append(f"{k.upper()} {'down' if v else 'up'}")
    if cur.get("dpad") != prev.get("dpad"):
        out.append(f"DPAD {cur.get('dpad')}")
    return out


class Hub:
    def __init__(self, server_url, send_speed=False):
        self.server = server_url.rstrip("/")
        self.send_speed = send_speed            # off: packets reach the arm exactly as the stock UWE-RArm firmware expects
        self.stop = threading.Event()
        self.lock = threading.RLock()
        self.clients = []                       # SSE queues
        self.last_client_t = time.time()
        # safety
        self.armed = False
        self.armed_since = None
        self.forward_control = None             # did the last pause/resume reach the server?
        # controller input seen by the local server
        self.latest, self.latest_recv, self.latest_count = None, 0.0, 0
        self.latest_wire = None                 # the same packet in the UWE-RArm wire format, what the arm reads
        # virtual ESP32 + arm (sim/armsim.py): always running, so the preview works with no hardware and while SAFE
        self.sim = ArmSim(model="stock", patch=True)
        self.sim.move_mm_s = 100.0                      # sequence poses are reached on a smooth straight line (UWE-RArm's linear move, 100 mm/s peak)   # our firmware: UWE-RArm stock + firmware/stock/patches (damper, failsafes, tap-to-save)
        self.sim_lock = threading.Lock()
        self._sim_status_sent = None
        self._cal_synced = False
        self._prev_y = False
        self.front_busy = False                 # the AI front door has a job running: the controller is ignored until it ends (see _front_loop)
        self._front_seen, self._front_note = None, 0.0
        self._step = {"state": "idle", "step": 0, "error": None}      # the last step the front door sent (step_start): see HubSender in lowlevel.py
        self._run_once = None
        self.phone_url = None                   # set by main() with --lan
        self.cell = Workcell()                  # boxes, keys, tray and the electromagnet (sim/workcell.py)
        self.packets = collections.deque(maxlen=500)
        self.packet_times = collections.deque(maxlen=400)
        self.stream_ok = False
        # services / logs
        self.logs = collections.defaultdict(lambda: collections.deque(maxlen=200))
        self.busy = {}                          # service name -> short action text while running
        self.cache = {"server": {}, "procs": {}, "git": {}}
        self.procs = {}                         # hub-launched Popen handles

    # ---- pub/sub -----------------------------------------------------------------
    def add_client(self):
        q = queue.Queue(maxsize=2000)
        with self.lock:
            self.clients.append(q)
            self.last_client_t = time.time()
        return q

    def remove_client(self, q):
        with self.lock:
            if q in self.clients:
                self.clients.remove(q)
            self.last_client_t = time.time()

    def publish(self, kind, data):
        msg = f"event: {kind}\ndata: {json.dumps(data, separators=(',', ':'))}\n\n"
        with self.lock:
            for q in list(self.clients):
                try:
                    q.put_nowait(msg)
                except queue.Full:
                    self.clients.remove(q)

    def log(self, src, line):
        ev = {"t": round(time.time(), 2), "src": src, "line": line}
        self.logs[src].append(ev)
        self.publish("log", ev)

    # ---- local server ----------------------------------------------------------------
    def _http(self, path, payload=None, timeout=1.0):
        data = None if payload is None else json.dumps(payload).encode()
        req = urllib.request.Request(self.server + path, data=data, method="GET" if data is None else "POST",
                                     headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read() or b"{}")

    def set_forward(self, enabled):
        """Pause/resume forwarding on the local server. True ok, False rejected/old server, None unreachable."""
        try:
            self._http("/control", {"forward": bool(enabled)})
            self.forward_control = True
        except urllib.error.HTTPError:
            self.forward_control = False
        except (urllib.error.URLError, OSError):
            self.forward_control = None
        return self.forward_control

    def _stream_reader(self):
        """Follow the local server's /stream and turn it into packet events."""
        prev = None
        while not self.stop.is_set():
            try:
                with urllib.request.urlopen(self.server + "/stream", timeout=5) as r:
                    self.stream_ok = True
                    for raw in r:
                        if self.stop.is_set():
                            return
                        line = raw.decode("utf-8", "replace").strip()
                        if not line:
                            continue
                        msg = json.loads(line)
                        raw, count, age = msg.get("state"), msg.get("count") or 0, msg.get("age_s")
                        if raw is None:
                            continue
                        if "LSX" in raw:                    # UWE-RArm wire format: the dashboard shows it as its richer state
                            wire, st = raw, internal_from_wire(raw)
                        else:                               # an older client still posting the previous format
                            try:
                                st = clean_state(raw)
                            except (ValueError, TypeError):
                                continue
                            wire = wire_from_internal(st)
                        now = time.time()
                        self.latest, self.latest_wire, self.latest_recv = st, wire, now - (age or 0.0)
                        if count != self.latest_count:
                            self.latest_count = count
                            self.packet_times.append(now)
                            ev = {"n": count, "t": round(self.latest_recv, 3), "s": st, "w": wire, "d": describe(prev, st)}
                            prev = st
                            self.packets.append(ev)
                            self.publish("packet", ev)
            except Exception:
                self.stream_ok = False
                time.sleep(1.5)

    def pps(self):
        now = time.time()
        n = sum(1 for t in self.packet_times if now - t <= 2.0)
        return round(n / 2.0, 1)

    def fresh_state(self):
        if self.latest is not None and time.time() - self.latest_recv < 1.0:
            return self.latest
        return None

    # ---- virtual ESP32 + arm ---------------------------------------------------------------
    def _sim_loop(self):
        """Run the arm model at 50 Hz on whatever the local server is receiving. No fresh input = no motion."""
        last, pose_t = time.monotonic(), 0.0
        while not self.stop.is_set():
            time.sleep(0.02)
            now = time.monotonic()
            dt, last = now - last, now
            wire = self.latest_wire if (self.latest_wire is not None and time.time() - self.latest_recv < STALE_S) else None
            if self.front_busy:
                wire = None                             # the AI's job owns the arm: the controller is only for setting up, so it cannot take over or start anything
            elif wire is None and self.sim.latched:
                wire = dict(IDLE_WIRE)                  # a started replay runs on without any controller input
            try:
                with self.sim_lock:
                    if wire is not None and wire.get("Y") and not self._prev_y:
                        self.sim.toggle_replay()        # Y: start or stop the replay (simulation only)
                    self._prev_y = bool(wire and wire.get("Y"))
                    self.sim.step(wire, dt)
                    snap = self._pose_snapshot() if now - pose_t >= 0.04 else None
                    if snap is not None:
                        self.cell.step(snap["points"][4], wire.get("X") if wire else False, now - pose_t if pose_t else 0.04)
                        # the virtual arm runs the same logic on the same input, so its saved list and replay schedule stand in for the
                        # emulated firmware's (which the hub cannot see); arrival is judged from the arm that is drawn
                        before = self.cell.magnet
                        self.cell.track_saved(self.sim.saved, self.sim.replaying, self.sim.replay_idx, snap["points"][4])
                        if self._run_once and self.cell.run_finished(self._run_once) and self.sim._lin is None:   # a straight-line move must finish first, or the last millimetres are cut off
                            self._run_once = None
                            self.sim.stop_replay()
                            self.log("hub", "sequence finished")
                        if getattr(self.cell, "restarted", False):
                            self.cell.restarted = False
                            self.log("hub", "replay: keys put back in the boxes for a fresh run")
                        if self.cell.magnet != before:
                            self.log("hub", "replay: magnet %s at saved position #%d" % ("ON" if self.cell.magnet else "off", self.cell.last_applied + 1))
                        snap["world"] = self.cell.snapshot()
                if snap is not None:
                    pose_t = now
                    snap["t"] = time.time()          # the page plays poses back on this clock, so network jitter does not show as stutter
                    self.publish("pose", snap)
            except Exception as e:                  # never let the simulation die
                self.log("hub", f"simulation error: {e}")

    def _pose_snapshot(self):
        """What the Control page draws: the virtual arm and the key world. Call with sim_lock held."""
        snap = self.sim.snapshot()
        snap["world"] = self.cell.snapshot()
        return snap

    def _post_text(self, path, text, timeout=0.6):
        req = urllib.request.Request(self.server + path, data=text.encode("utf-8"), method="POST",
                                     headers={"Content-Type": "text/plain; charset=utf-8"})
        with urllib.request.urlopen(req, timeout=timeout) as r:
            r.read()

    def push_calibration(self):
        with self.sim_lock:
            cal = {"jointLimits": [list(p) for p in self.sim.limits], "jointHomes": list(self.sim.homes)}
        try:
            self._http("/calibration", cal)
            return True
        except Exception:
            return False

    cal_source = "default"                          # where the virtual arm's limits and homes came from: default | local server | end server | cache

    def push_speed(self):
        """Send the damper to the server as "maxSpeed", which it adds to every packet for the real arm. The firmware
        accepts 1-60 deg/s, so 0 (no limit in the simulation) goes as the 60 deg/s ceiling.
        Only with --send-speed: the stock firmware has no damper, so by default the slider affects the simulation only."""
        if not self.send_speed:
            return True
        with self.sim_lock:
            rate = self.sim.rate
        try:
            self._http("/control", {"maxSpeed": min(60, max(1, rate or 60))})
            return True
        except Exception:
            return False

    def _sync_arm_channel(self, health):
        """Keep the server's /calibration and /status in step with the virtual arm, like the real ESP32 does."""
        if not health:
            self._cal_synced = False                # a restarted server has lost both: sync again when it is back
            self._speed_synced = False
            self._sim_status_sent = None
            return
        if not self._cal_synced:
            try:
                cal = self._http("/calibration", timeout=0.8)
                with self.sim_lock:
                    changed = self.sim.limits != cal["jointLimits"] or self.sim.homes != cal["jointHomes"]
                    if changed:                     # only then: loading resets the arm to home
                        self.sim.set_calibration(cal["jointLimits"], cal["jointHomes"])
                if changed:
                    self.log("hub", "virtual arm: loaded calibration from the server")
                self._cal_synced = True
            except urllib.error.HTTPError as e:
                if e.code == 404 and self.push_calibration():
                    self.log("hub", "virtual arm: no calibration on the server, sent the default")
                    self._cal_synced = True
            except (urllib.error.URLError, OSError, KeyError, ValueError, TypeError):
                pass
        if not getattr(self, "_speed_synced", False):
            self._speed_synced = self.push_speed()
        with self.sim_lock:
            status = self.sim.status
        if status != self._sim_status_sent:
            try:
                self._post_text("/status", status)
                self._sim_status_sent = status
            except (urllib.error.URLError, OSError):
                pass

    # ---- points: a few fixed places to move between, to watch the inverse kinematics and the straight-line move at work ----
    POINTS_FILE = ROOT / "tuning" / "points.json"
    # Sam's test points, in the order his demo loop (UWE-RArm main.cpp) visits them: the tool angle is 0 throughout
    DEFAULT_POINTS = [{"name": n, "x": x, "y": 200.0, "z": z, "angle": 0.0, "on": True}
                      for n, x, z in (("A", -100.0, 100.0), ("B", 0.0, 100.0), ("C", 0.0, 300.0), ("D", 0.0, 100.0), ("E", 100.0, 100.0))]

    def _points_load(self):
        if self.points is None:
            pts = [dict(p) for p in self.DEFAULT_POINTS]
            try:
                saved = json.loads(self.POINTS_FILE.read_text(encoding="utf-8"))
                for i, p in enumerate(saved[:len(pts)]):
                    pts[i].update({k: p[k] for k in ("name", "x", "y", "z", "angle", "on") if k in p})
            except (OSError, ValueError, TypeError):
                pass
            self.points = pts
        return self.points

    def _points_save(self):
        try:
            self.POINTS_FILE.parent.mkdir(parents=True, exist_ok=True)
            self.POINTS_FILE.write_text(json.dumps(self.points, indent=2), encoding="utf-8")
        except OSError:
            pass

    def points_status(self):
        pts = self._points_load()
        with self.sim_lock:
            ik = [self.sim.ik_report((p["x"], p["y"], p["z"], p["angle"])) for p in pts]
            snap = self.sim.snapshot()
        return {"points": [dict(p) for p in pts], "ik": ik, "loop": bool(self.points_loop), "arm": {"xyz": snap["xyz"], "tool_angle": snap["tool_angle"],
                "angles": snap["angles"], "linear": snap.get("linear"), "mode": snap["mode"]}}

    def _points_check_free(self):
        if self.task.get("state") in ("working", "running"):
            raise RuntimeError("the arm is busy with something else: let it finish first")

    def points_action(self, d):
        a = d.get("action")
        pts = self._points_load()
        idx = int(d.get("index", -1)) if a in ("set", "here", "enable", "go") else -1
        if a in ("set", "here", "enable", "go") and not (0 <= idx < len(pts)):
            raise ValueError("index must be 0 to %d" % (len(pts) - 1))
        if a == "set":
            vals = {}
            for k, lim in (("x", 1000.0), ("y", 1000.0), ("z", 1000.0), ("angle", 180.0)):
                if k in d:
                    v = float(d[k])
                    if not (math.isfinite(v) and abs(v) <= lim):
                        raise ValueError("%s must be a number between -%g and %g" % (k, lim, lim))
                    vals[k] = round(v, 1)
            pts[idx].update(vals)
            self._points_save()
        elif a == "here":
            with self.sim_lock:
                x, y, z, th = self.sim.pose()
            pts[idx].update({"x": round(x, 1), "y": round(y, 1), "z": round(z, 1), "angle": round(th, 1)})
            self._points_save()
        elif a == "enable":
            pts[idx]["on"] = bool(d.get("on"))
            self._points_save()
        elif a == "go":
            self._points_check_free()
            self.points_loop = False
            p = pts[idx]
            self.load_sequence(SEQ.validate({"format": SEQ.FORMAT, "poses": [{"x": p["x"], "y": p["y"], "z": p["z"], "angle": p["angle"], "action": None}]}), False, True)
            self.log("hub", "points: moving to %s (%.0f, %.0f, %.0f, tool %.0f deg)" % (p["name"], p["x"], p["y"], p["z"], p["angle"]))
        elif a == "loop":
            if d.get("on"):
                self._points_check_free()
                chosen = [p for p in pts if p["on"]]
                if len(chosen) < 2:
                    raise ValueError("switch on at least two points to move between")
                with self.sim_lock:
                    bad = [p["name"] for p in chosen if not self.sim.ik_report((p["x"], p["y"], p["z"], p["angle"]))["reachable"]]
                if bad:
                    raise ValueError("the arm cannot reach point %s: see why under the point" % ", ".join(bad))
                with self.sim_lock:
                    self.sim.stop_replay()
                    self.sim.saved[:] = [(p["x"], p["y"], p["z"], p["angle"]) for p in chosen]
                    self.sim.saved_speed[:] = []
                    self.cell.saved_magnet = [False] * len(chosen)
                    self.cell.reset_keys_on_lap = False
                    self.cell.last_applied = None
                    self._run_once = None
                    self.sim.start_replay(wait_arrival=True, once=False)
                self.points_loop = True
                self.log("hub", "points: moving between %s in a loop" % ", ".join(p["name"] for p in chosen))
            else:
                self._points_stop()
        elif a == "stop":
            self._points_stop()
        else:
            raise ValueError("unknown action")
        return self.points_status()

    def _points_stop(self):
        if self.points_loop:
            self.points_loop = False
        with self.sim_lock:
            self.sim.stop_replay()
        self._run_once = None
        self.log("hub", "points: stopped (the arm stays where it is)")

    # ---- safety ----------------------------------------------------------------------------
    def set_armed(self, on):
        with self.lock:
            on = bool(on)
            if on == self.armed:
                return
            self.armed = on
            self.armed_since = time.time() if on else None
        res = self.set_forward(on)
        self.log("hub", f"output {'ARMED' if on else 'SAFE'}"
                        + ("" if res else "  (warning: could not change forwarding on the local server)"))

    def _enforce(self):
        """Keep the server's forwarding switch matching the armed flag, and apply the dead-man rule."""
        fe = self.cache["server"].get("forward_enabled")
        if fe is not None and fe != self.armed:
            self.set_forward(self.armed)
        with self.lock:
            idle = not self.clients and time.time() - self.last_client_t > DEADMAN_S
        if self.armed and idle:
            self.log("hub", "no dashboard connected: returning to SAFE")
            self.set_armed(False)

    # ---- processes ----------------------------------------------------------------------------
    def run(self, src, cmd, cwd=None, env=None, timeout=900):
        """Run a command, streaming its output into the log. Returns (returncode, output text)."""
        self.log(src, "$ " + " ".join(str(c) for c in cmd))
        env = dict(os.environ, **(env or {}))
        out = []
        try:
            p = subprocess.Popen([str(c) for c in cmd], cwd=cwd or ROOT, env=env, stdout=subprocess.PIPE,
                                 stderr=subprocess.STDOUT, text=True, errors="replace", creationflags=NOWIN)
            t0 = time.time()
            for line in p.stdout:
                line = line.rstrip()
                out.append(line)
                if line.strip():
                    self.log(src, line[:300])
                if time.time() - t0 > timeout:
                    p.kill()
                    self.log(src, "timed out")
                    break
            p.wait(timeout=10)
            return p.returncode, "\n".join(out)
        except FileNotFoundError:
            self.log(src, f"command not found: {cmd[0]}")
            return 127, ""
        except Exception as e:
            self.log(src, f"error: {e}")
            return 1, ""

    def _quick(self, cmd, timeout=6):
        try:
            r = subprocess.run([str(c) for c in cmd], capture_output=True, text=True, errors="replace",
                               timeout=timeout, creationflags=NOWIN, cwd=ROOT)
            return r.returncode, (r.stdout or "").strip()
        except Exception:
            return 1, ""

    def scan_processes(self):
        procs = {}
        if not IS_WIN:
            return procs
        rc, out = self._quick(["powershell", "-NoProfile", "-Command",
                               "Get-CimInstance Win32_Process -Filter \"Name='python.exe'\" | "
                               "ForEach-Object { \"$($_.ProcessId)|$($_.CommandLine)\" }"], timeout=12)
        for line in out.splitlines():
            pid, _, cmd = line.partition("|")
            if "controller_gui.py" in cmd:
                procs["gui"] = int(pid)
            elif re.search(r"server\.py", cmd) and "hub.py" not in cmd:
                procs["server_python"] = int(pid)
        return procs

    def kill_pid(self, pid):
        if IS_WIN:
            self._quick(["taskkill", "/PID", str(pid), "/T", "/F"])
        else:
            try:
                os.kill(pid, 15)
            except OSError:
                pass

    def env_forward(self):
        """FORWARD_URL from .env for a hub-launched Python server. Never sent to the browser."""
        f = ROOT / ".env"
        if f.exists():
            for line in f.read_text(encoding="utf-8", errors="replace").splitlines():
                if line.startswith("FORWARD_URL="):
                    return line.split("=", 1)[1].strip()
        return ""

    # ---- service actions --------------------------------------------------------------------------
    def service_action(self, name, action):
        """Start a service action in a thread. Returns (ok, message)."""
        if name not in ("server_python", "gui"):
            return False, "unknown service"
        if action not in ("start", "stop", "restart"):
            return False, "unknown action"
        with self.lock:
            if name in self.busy:
                return False, f"{name} is busy ({self.busy[name]})"
            if name == "server_python" and action != "stop" and self.cache["server"].get("health") \
                    and "server_python" not in self.cache["procs"]:
                return False, "a local server is already running (started elsewhere). Stop it first."
            self.busy[name] = f"{action}ing"
        threading.Thread(target=self._do_service, args=(name, action), daemon=True).start()
        return True, f"{name}: {action} started"

    def _do_service(self, name, action):
        try:
            if name == "server_python":
                if action in ("stop", "restart"):
                    pid = self.cache["procs"].get("server_python")
                    if pid:
                        self.kill_pid(pid)
                    self.procs.pop("server_python", None)
                    self.log(name, "stopped")
                if action in ("start", "restart"):
                    env = {}
                    fwd = self.env_forward()
                    if fwd:
                        env["FORWARD_URL"] = fwd
                    p = subprocess.Popen([sys.executable, str(ROOT / "server.py"), "--port", "8000"], cwd=ROOT,
                                         env=dict(os.environ, **env), stdout=subprocess.DEVNULL,
                                         stderr=subprocess.DEVNULL, creationflags=NOWIN)
                    self.procs["server_python"] = p
                    self.log(name, f"started (pid {p.pid})" + ("" if fwd else "; no FORWARD_URL in .env, not forwarding"))
            elif name == "gui":
                if action in ("stop", "restart"):
                    pid = self.cache["procs"].get("gui")
                    if pid:
                        self.kill_pid(pid)
                    self.log(name, "stopped")
                if action in ("start", "restart"):
                    flags = (subprocess.CREATE_NEW_PROCESS_GROUP if IS_WIN else 0)
                    p = subprocess.Popen([sys.executable, str(ROOT / "controller_gui.py"), "--url", self.server + "/input"],
                                         cwd=ROOT, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, creationflags=flags)
                    self.log(name, f"started (pid {p.pid}), sending sticks to the server")
        finally:
            self.cache["procs"] = self.scan_processes() or self.cache["procs"]
            time.sleep(0.5)
            with self.lock:
                self.busy.pop(name, None)

    # ---- info ---------------------------------------------------------------------------------------
    def git_info(self):
        def g(*a):
            return self._quick(["git", "-C", str(ROOT), *a], timeout=6)
        rc, branch = g("rev-parse", "--abbrev-ref", "HEAD")
        if rc != 0:
            return {"available": False}
        _, log = g("log", "-12", "--pretty=format:%h%x1f%s%x1f%cr")
        commits = [dict(zip(("h", "s", "when"), l.split("\x1f"))) for l in log.splitlines() if l]
        _, st = g("status", "--porcelain")
        _, ahead = g("log", "origin/main..HEAD", "--oneline")
        _, url = g("remote", "get-url", "origin")
        url = re.sub(r"^(https://)[^@/]+@", r"\1", url)
        url = re.sub(r"\.git$", "", url)
        return {"available": True, "branch": branch, "dirty": len([l for l in st.splitlines() if l.strip()]),
                "unpushed": len([l for l in ahead.splitlines() if l.strip()]), "commits": commits, "url": url}

    def _poller(self):
        n = 0
        while not self.stop.is_set():
            c = self.cache
            try:
                health = False
                try:
                    self._http("/health", timeout=0.6)
                    health = True
                except Exception:
                    pass
                srv = {"health": health}
                if health:
                    try:
                        s = self._http("/state", timeout=0.8)
                        srv["forward_enabled"] = s.get("forward_enabled")
                        srv["forward"] = s.get("forward")
                        srv["count"] = s.get("count")
                    except Exception:
                        pass
                c["server"] = srv
                self._sync_arm_channel(health)
                if n % 5 == 0:
                    procs = self.scan_processes()
                    for k, p in list(self.procs.items()):          # hub-launched server counts even if scan fails
                        if p.poll() is None:
                            procs.setdefault(k, p.pid)
                    c["procs"] = procs
                if n % 15 == 0:
                    c["git"] = self.git_info()
                self._enforce()
            except Exception as e:
                self.log("hub", f"poller error: {e}")
            n += 1
            self.stop.wait(1.0)

    def service_states(self):
        c = self.cache
        health = c["server"].get("health", False)
        procs = c["procs"]
        s = {
            "server_python": {"state": "running" if "server_python" in procs else "stopped",
                              "detail": f"pid {procs['server_python']}" if "server_python" in procs else "not running"},
            "gui": {"state": "running" if "gui" in procs else "stopped",
                    "detail": f"pid {procs['gui']}" if "gui" in procs else "not running"},
        }
        for k, v in s.items():
            if k in self.busy:
                v["state"], v["detail"] = "busy", self.busy[k]
        mode = "none"
        if health:
            mode = "python" if "server_python" in procs else "external"
        return s, mode

    def snapshot(self):
        services, mode = self.service_states()
        srv = self.cache["server"]
        fwd = srv.get("forward") or {}
        age = None if not self.latest_recv else round(time.time() - self.latest_recv, 2)
        return {
            "t": round(time.time(), 2),
            "armed": self.armed, "armed_since": self.armed_since, "forward_control": self.forward_control,
            "pps": self.pps(), "last_packet_age": age, "packet_count": self.latest_count,
            "server": {"health": srv.get("health", False), "stream": self.stream_ok, "mode": mode,
                       "forward_enabled": srv.get("forward_enabled"),
                       "forward": {"configured": bool(fwd) or bool(self.env_forward()),
                                   "ok": fwd.get("ok"), "sent": fwd.get("sent"), "failed": fwd.get("failed"),
                                   "error": (fwd.get("error") or "")[:80] or None}},
            "services": services,
            "config": {"env_present": (ROOT / ".env").exists(), "forward_url_set": bool(self.env_forward())},
            "project": self.cache["git"],
            "sim": self._sim_snapshot(),
            "phone_url": self.phone_url,
            "build": BUILD,
        }

    # ---- state packet and the task runner ------------------------------------------------------------------------
    def state_packet(self):
        return self._state_packet_core()

    def _state_packet_core(self):
        """What an AI needs to see before it decides: pose, home grip, magnet, what is running, where the keys are."""
        from sim.armsim import forward_kin
        with self.sim_lock:
            x, y, z, th = self.sim.pose()
            hx, hy, hz, _ = forward_kin(self.sim._home_angles(), self.sim.tool)
            at_home = math.dist((x, y, z), (hx, hy, hz)) < 8.0 and not self.sim.replaying
            held = self.cell.held
            return {"format": "roobot-arm-state", "version": 1, "time": time.time(), "build": BUILD, "source": "virtual",
                    "pose": {"x": round(x, 1), "y": round(y, 1), "z": round(z, 1), "angle": round(th, 1)},
                    "at_home": at_home, "magnet": self.cell.magnet, "holding": held is not None, "home_grip": at_home and not self.cell.magnet and held is None,
                    "mode": "running" if self.sim.replaying else self.sim.mode, "saved": len(self.sim.saved), "running_step": self.sim.replay_idx if self.sim.replaying else None,
                    "keys": {str(k["id"]): self.cell.where(k) for k in self.cell.keys}, "last_run": self.last_run, "last_move": self.last_move, "task": dict(self.task),
                    "ai": "groq" if AGENT.api_key() else "keywords", "armed": self.armed, "poses": [list(p) for p in self.sim.saved]}

    task = {"state": "idle"}
    last_run = None
    last_move = None                                # {"dx","dy","dz"} of the nudge done most recently, while it is still the last thing done (so "move it back" can reverse it)
    points = None                                   # three points of the user's choosing to move between (see points_action)
    points_loop = False
    chat = []                                       # the conversation shown on the Chat page: user / ai / robot / error messages
    _chat_seq = 0

    def chat_add(self, role, text, **extra):
        """Append one message; ids only grow, so a page can ask for everything after the last id it has."""
        Hub._chat_seq += 1
        m = {"id": Hub._chat_seq, "t": round(time.time(), 2), "role": role, "text": str(text), **extra}
        self.chat.append(m)
        del self.chat[:-300]
        return m

    def chat_since(self, since=0):
        return {"messages": [m for m in self.chat if m["id"] > since], "state": self.task.get("state", "idle"),
                "ai": "groq" if AGENT.api_key() else "keywords"}

    # ---- the arm's front door (server.py /arm/...): typed/spoken requests AND buttons both go there when it is running; only typed/spoken
    # requests ever reach the AI (a button already names its action) ----
    def _front(self, path, body=None, timeout=4.0):
        """(status, dict) from the input server's front door, or None when it is not there (old server, not running, --ai off)."""
        req = urllib.request.Request(self.server + path, data=None if body is None else json.dumps(body).encode(), method="GET" if body is None else "POST",
                                     headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return r.status, json.loads(r.read() or b"{}")
        except urllib.error.HTTPError as e:
            if e.code in (404, 503):
                return None
            try:
                return e.code, json.loads(e.read() or b"{}")
            except ValueError:
                return None
        except (urllib.error.URLError, OSError, ValueError):
            return None

    def _front_ask(self, request):
        """Send the words to the front door and show what it said in the chat. True when it handled the request, False to use the old path."""
        got = self._front("/arm/request", {"v": 1, "id": "hub%d" % Hub._chat_seq, "text": request})
        if got is None:
            return False
        code, r = got
        self.chat_add("user", request)
        kind = r.get("kind")
        if kind == "error" or code >= 400:
            e = r.get("error") or {}
            self.chat_add("error", r.get("message") or e.get("title") or "The request was refused", detail=e.get("detail"), hint=e.get("hint"), code=e.get("code"), state="failed")
        else:
            self.chat_add("robot", r.get("message", ""), state="stopped" if kind == "stopped" else self.task.get("state", "idle"))
        if kind == "started":
            self.task = {"state": "working", "request": request, "log": [], "error": None, "warning": None}
            threading.Thread(target=self._front_follow, args=(r.get("job"), (r.get("action") or {}).get("action") == "plan"), daemon=True).start()
        return True

    def _front_follow(self, job, plan=False):
        """Watch one job and put its news in the chat: retries and recovery as they happen, then the final result. For a multi-part request
        (plan) a finished step is followed by the next step's job, and only the last one says Done."""
        seen, end = None, time.time() + 900
        while time.time() < end:
            got = self._front("/arm/job")
            if got and got[0] == 200 and got[1].get("job") == job:
                j = got[1]
                msg = j.get("message") or ""
                if msg != seen and any(w in msg for w in ("Retrying", "Recovering")):
                    self.chat_add("robot", msg, state="working")
                seen = msg
                if j["status"] in ("done", "failed", "stopped"):
                    e = j.get("error")
                    if j["status"] == "failed":
                        self.task = {"state": "failed", "request": "", "log": [], "error": e, "warning": None}
                        self.chat_add("error", msg or "The job failed", detail=(e or {}).get("detail"), hint=(e or {}).get("hint"), code=(e or {}).get("code"), state="failed")
                    else:
                        if plan and j["status"] == "done":
                            nxt = None
                            for _ in range(20):                          # the next step starts a moment after this one ends
                                g = self._front("/arm/job")
                                if g and g[0] == 200 and g[1].get("job") != job:
                                    nxt = g[1].get("job")
                                    break
                                time.sleep(0.25)
                            if nxt:
                                self.chat_add("robot", "Step done. Next: %s" % (g[1].get("message") or ""), state="working")
                                job, seen = nxt, None
                                continue
                        self.task = {"state": "done" if j["status"] == "done" else "stopped", "request": "", "log": [], "error": None, "warning": None}
                        self.chat_add("robot", "Done." if j["status"] == "done" else "Stopped.", state=self.task["state"])
                    return
            time.sleep(0.5)
        self.task = {"state": "failed", "request": "", "log": [], "error": None, "warning": None}
        self.chat_add("error", "Lost track of the job (no result after 15 minutes).", state="failed")

    def ask(self, request):
        """Start a task from plain language. With the arm's front door running (server.py /arm/...) the words go there: the AI chooses from a fixed menu
        and the route is calculated from the stored coordinates. Without it, the old way: make sure the arm is at home grip, pick a sequence, run it once."""
        request = str(request).strip()[:500]
        if not request:
            raise ValueError("say what you want done")
        if PRE.is_stop(request):                       # first, before any busy check, AI or network call
            self._front("/arm/stop", {})                # best effort: the front door's own job stops too
            return self._stop_now(request)
        if self._front_ask(request):
            return
        raise RuntimeError("the arm's front door is not running: start server.py (the AI front door) first")

    def _tlog(self, msg, state=None, chat=True):
        self.task["log"].append(msg)
        if state:
            self.task["state"] = state
        self.log("agent", msg)
        if chat:
            self.chat_add("robot", msg, state=self.task.get("state"))

    def _wait(self, cond, timeout):
        end = time.time() + timeout
        while time.time() < end:
            if cond():
                return True
            time.sleep(0.2)
        return False

    def _fail(self, e):
        """Stop the task with a structured error the dashboards can show: {code, title, detail, hint}."""
        self.task["error"] = e
        self._tlog("%s%s" % (e["title"], (". " + e["hint"]) if e.get("hint") else ""), "failed", chat=False)
        self.chat_add("error", e["title"], detail=e.get("detail"), hint=e.get("hint"), code=e.get("code"), state="failed")

    _tid = 0                                           # task number: a stop bumps it, so a task that was running knows it must not carry on

    def _stop_now(self, request, echo=True):
        """Stop moving right now, without asking the AI: end a sequence run and any replay. The arm holds where it is."""
        Hub._tid += 1
        if echo:
            self.chat_add("user", request)
        self._run_once = None
        self.last_move = None
        with self.sim_lock:
            self.sim.stop_replay()
        self.task = {"state": "stopped", "request": request, "log": ["Stopped"], "error": None, "warning": None}
        self.log("agent", "stopped on request")
        self.chat_add("robot", "Stopped. The arm holds where it is.", state="stopped")

    def _send_home(self, st, release):
        """Start the move home (B). release=True switches the magnet off first, as a sequence run needs."""
        with self.sim_lock:
            self.sim.stop_replay()
            if release:
                self.cell.set_magnet(False)
            self.sim.go_home()





    # ---- speed tuner: runs the sequence headless in a private virtual arm, so it never moves the live arm or the one on screen ----




    # ---- real-arm trials: the tuned speeds run on the arm, a fraction of them at first, and what the person sees corrects the limits ----






    def load_sequence(self, pkt, reverse=False, run=False):
        """Put a sequence into the (cleared) saved list; optionally play it backwards and/or run it once."""
        seq = SEQ.validate(pkt)
        if reverse:
            seq = SEQ.reverse(seq)
        saved, mag = SEQ.to_saved(seq)
        with self.sim_lock:
            self.sim.stop_replay()
            self.sim.saved[:] = saved
            self.sim.saved_speed[:] = SEQ.speeds_of(seq)    # per-pose speeds from the tuner (None = the damper setting)
            self.cell.saved_magnet = mag
            self.cell.reset_keys_on_lap = not run         # a one-off run starts from the world as it is: a reversed task needs the key where it was left
            self.cell.forget_replay()
            self._run_once = len(saved) if run else None
            if run:
                self.sim.start_replay(wait_arrival=True, once=True)
        if run:
            self.log("hub", "running sequence %s%s once" % (seq["name"] or "(unnamed)", " (reversed)" if reverse else ""))
        return seq

    def _t(self, seconds):
        """(Used to stretch waits when a real arm was following through the backend, which moved slower than the virtual one. Mirror mode moves the
        real arm itself, at the virtual arm's own pace, so there is nothing to stretch any more - kept so callers don't need to change.)"""
        return seconds

    # ---- steps from the arm's front door (server.py --ai hub): the end-user page and the dashboard drive the SAME virtual arm. One pose per call, the
    # shapes are the placeholder step message (contract.step_message).
    def _step_refuse(self, code, title, detail="", hint=""):
        return {"accepted": False, "error": {"code": code, "title": title, "detail": detail, "hint": hint}}

    def step_start(self, msg):
        t = msg.get("target") if isinstance(msg, dict) else None
        try:
            x, y, z, a = (float(t[k]) for k in ("x", "y", "z", "pitch"))
            n = int(msg.get("step") or 1)
        except (TypeError, KeyError, ValueError):
            return self._step_refuse("BAD_REQUEST", "That is not a step the hub understands")
        act = {"on": "grab", "off": "release", None: None}.get(msg.get("magnet"), "bad")
        if act == "bad" or not all(math.isfinite(c) for c in (x, y, z, a)):
            return self._step_refuse("BAD_REQUEST", "That is not a step the hub understands")
        if self._run_once is not None or self.task.get("state") in ("working", "running"):
            return self._step_refuse("BUSY", "The arm is busy", "The hub is already moving the arm.", "Wait for it to finish, or stop it first.")
        with self.sim_lock:
            reachable = bool(self.sim.ik_report((x, y, z, a))["reachable"])
        if not reachable:
            return self._step_refuse("UNREACHABLE", "The arm cannot reach that point", "x %.0f, y %.0f, z %.0f is outside what the arm can do." % (x, y, z), "Teach a closer position.")
        pose = {"x": x, "y": y, "z": z, "angle": a, "action": act}
        try:
            self.load_sequence({"format": SEQ.FORMAT, "version": SEQ.VERSION, "name": "", "poses": [pose]}, False, True)
        except ValueError as e:
            return self._step_refuse("REFUSED", "The hub would not run that step", str(e))
        self._step = {"state": "moving", "step": n - 1, "n": n, "error": None}
        return {"accepted": True}

    def step_status(self):
        s = self._step
        if s["state"] == "moving" and self._run_once is None:
            s["state"], s["step"] = "idle", s.get("n", s["step"])
        return {"state": s["state"], "step": s["step"], "error": s["error"]}

    def step_stop(self):
        self._stop_now("stopped from the front door", echo=False)
        self._step = {"state": "idle", "step": self._step.get("n", 0), "error": None}

    def _front_loop(self):
        """Show the front door's arm in the viewer, and keep the controller out while a job runs. The front door (server.py /arm/state) reports its busy flag
        and the tool-tip pose; while its job runs, and once after it ends, the virtual arm is put at that pose (inverse kinematics, display only).
        NOT while the output is ARMED."""
        while not self.stop.is_set():
            got = self._front("/arm/state", timeout=1.0)
            if got is None or got[0] != 200:
                self.front_busy = False
                time.sleep(2.0)                         # no front door: look again now and then
                continue
            st = got[1]
            self.front_busy = bool(st.get("busy"))
            pose = st.get("pose")
            if st.get("sender") == "hub":               # the front door drives THIS virtual arm: its pose is ours already, nothing to show
                time.sleep(0.1 if self.front_busy else 0.3)
                continue
            if pose and (self.front_busy or pose != self._front_seen):
                if self.armed:
                    if time.time() - self._front_note > 30.0:
                        self._front_note = time.time()
                        self.log("hub", "the front door's arm is not shown while the real arm is ARMED")
                else:
                    try:
                        with self.sim_lock:
                            g = inverse_kin((pose["x"], pose["y"], pose["z"], pose["angle"]), self.sim.angles, self.sim.limits, self.sim.tool)
                            if g is not None:
                                self.sim.angles = tuple(g)
                                if self.sim.model == "stock":                       # the stock-firmware model keeps its own target as well
                                    self.sim._t_ang = tuple(g)
                                    self.sim._t_pos = forward_kin(g, self.sim.tool)
                                self.sim.moved += 1
                                self.sim.mode = "idle"
                            elif self._front_seen != pose:
                                self.log("hub", "the viewer cannot show the front door's arm at (%.0f, %.0f, %.0f): outside the virtual arm's limits" % (pose["x"], pose["y"], pose["z"]))
                        self._front_seen = pose
                    except Exception as e:
                        self.log("hub", "could not show the front door's arm: %s" % e)
            time.sleep(0.1 if self.front_busy else 0.3)


    def _sim_snapshot(self):
        with self.sim_lock:
            return self._pose_snapshot()

    def hello(self):
        return {"status": self.snapshot(), "packets": list(self.packets)[-120:],
                "logs": {k: list(v)[-80:] for k, v in self.logs.items()}}

    def start(self):
        for fn in (self._stream_reader, self._poller, self._sim_loop, self._front_loop):
            threading.Thread(target=fn, daemon=True).start()
        threading.Thread(target=self._ticker, daemon=True).start()
        self.set_forward(False)                     # start SAFE: the server must not forward until ARMED

    def _ticker(self):
        while not self.stop.is_set():
            self.publish("status", self.snapshot())
            self.stop.wait(1.0)

    def shutdown(self):
        self.stop.set()
        self.armed = False
        self.set_forward(True)                      # leave the server as it behaved before the hub existed


HUB = None
HTTPD = None
BUILD = code_stamp()                # which code this running hub loaded
LAN_TOKEN = None                    # set with --lan: other devices on the network need this key


class Handler(BaseHTTPRequestHandler):
    server_version = "RobotArmHub/0.1"

    # ---- helpers ----
    def log_message(self, fmt, *args):
        pass

    def _json(self, code, payload):
        body = json.dumps(payload).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    _new_cookie = False

    def end_headers(self):
        if self._new_cookie:
            self.send_header("Set-Cookie", f"hubkey={LAN_TOKEN}; Path=/; Max-Age=31536000; SameSite=Lax; HttpOnly")
        super().end_headers()

    def _lan_ok(self):
        """A request from another device (phone) is allowed only with the key from the launcher's link, in the URL or a cookie."""
        if not LAN_TOKEN:
            return False
        q = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query).get("key", [""])[0]
        ck = ""
        for part in (self.headers.get("Cookie") or "").split(";"):
            k, _, v = part.strip().partition("=")
            if k == "hubkey":
                ck = v
        if hmac.compare_digest(q, LAN_TOKEN):
            self._new_cookie = True
        elif not hmac.compare_digest(ck, LAN_TOKEN):
            return False
        origin = self.headers.get("Origin")
        return not origin or urllib.parse.urlparse(origin).netloc == self.headers.get("Host")

    def _is_local(self):
        return self.client_address[0] in ("127.0.0.1", "::1", "::ffff:127.0.0.1")

    def _host_ok(self):
        if not self._is_local():
            return self._lan_ok()
        host = (self.headers.get("Host") or "").split(":")[0]
        if host not in ("127.0.0.1", "localhost"):
            return False
        origin = self.headers.get("Origin")
        if origin:
            m = re.match(r"^https?://(127\.0\.0\.1|localhost)(:\d+)?$", origin)
            if not m:
                return False
        return True

    def _body(self):
        try:
            n = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            n = 0
        if n <= 0 or n > 65536:
            return {}
        try:
            d = json.loads(self.rfile.read(n))
            return d if isinstance(d, dict) else {}
        except json.JSONDecodeError:
            return {}

    # ---- GET ----
    def do_GET(self):
        path = self.path.split("?")[0]
        public = path in ("/apple-touch-icon.png", "/icon-192.png", "/icon-512.png")      # home-screen icons are fetched without cookies
        if not public and not self._host_ok():
            if not self._is_local() and path in ("/", "/index.html"):
                return self._json(403, {"error": "open the link the launcher printed: it carries the key for this hub"})
            return self._json(403, {"error": "forbidden host"})
        if path == "/manifest.webmanifest":
            start = "/?key=%s#/arm" % LAN_TOKEN if (LAN_TOKEN and not self._is_local()) else "/#/arm"
            return self._json(200, {"name": "Arm Hub", "short_name": "Arm Hub", "start_url": start, "scope": "/", "display": "standalone",
                                    "orientation": "any", "background_color": "#0e1013", "theme_color": "#0e1013",
                                    "icons": [{"src": "/icon-192.png", "sizes": "192x192", "type": "image/png", "purpose": "any maskable"},
                                              {"src": "/icon-512.png", "sizes": "512x512", "type": "image/png", "purpose": "any maskable"}]})
        if path == "/api/status":
            return self._json(200, HUB.snapshot())
        if path == "/api/state":
            return self._json(200, HUB.state_packet())
        if path == "/api/step/status":
            return self._json(200, HUB.step_status())
        if path == "/api/points":
            return self._json(200, HUB.points_status())
        if path == "/api/chat":
            q = urllib.parse.parse_qs(self.path.partition("?")[2])
            try:
                since = int((q.get("since") or ["0"])[0])
            except ValueError:
                since = 0
            return self._json(200, HUB.chat_since(since))
        if path == "/api/events":
            return self._events()
        if path == "/":
            path = "/index.html"
        f = (STATIC / path.lstrip("/")).resolve()
        if STATIC.resolve() not in f.parents or not f.is_file():
            return self._json(404, {"error": "not found"})
        body = f.read_bytes()
        if f.name == "index.html":     # inline the icon sprite: local <use> references never flicker or re-fetch
            sprite = (STATIC / "icons.svg").read_text(encoding="utf-8")
            inner = re.sub(r"^<svg[^>]*>|</svg>\s*$", "", sprite.strip())
            body = body.replace(b"<!--ICONS-->", ('<svg width="0" height="0" style="position:absolute" aria-hidden="true">'
                                                  + inner + "</svg>").encode("utf-8"))
        self.send_response(200)
        ctype = CTYPES.get(f.suffix) or mimetypes.guess_type(str(f))[0] or "application/octet-stream"
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-cache")
        self.end_headers()
        self.wfile.write(body)

    def _events(self):
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("X-Accel-Buffering", "no")
        self.end_headers()
        q = HUB.add_client()
        try:
            self.wfile.write(f"event: hello\ndata: {json.dumps(HUB.hello(), separators=(',', ':'))}\n\n".encode())
            self.wfile.flush()
            while not HUB.stop.is_set():
                try:
                    msg = q.get(timeout=10)
                except queue.Empty:
                    msg = ": keepalive\n\n"
                self.wfile.write(msg.encode())
                self.wfile.flush()
        except OSError:
            pass
        finally:
            HUB.remove_client(q)

    # ---- POST ----
    def do_POST(self):
        if not self._host_ok() or self.headers.get("X-Hub") != "1":
            return self._json(403, {"error": "forbidden"})
        path, d = self.path.split("?")[0], self._body()
        try:
            if path == "/api/arm":
                HUB.set_armed(bool(d.get("armed")))
                return self._json(200, {"armed": HUB.armed, "forward_control": HUB.forward_control})
            if path == "/api/step":
                return self._json(200, HUB.step_start(d))
            if path == "/api/step/stop":
                HUB.step_stop()
                return self._json(200, {})
            if path == "/api/input":
                st = clean_state(d)
                if not HUB.armed:
                    return self._json(200, {"sent": False, "reason": "safe"})
                try:
                    HUB._http("/input", wire_from_internal(st), timeout=1.0)
                    return self._json(200, {"sent": True})
                except Exception:
                    return self._json(502, {"sent": False, "reason": "local server unreachable"})
            if path == "/api/sim":              # the virtual arm: damper, tool length, calibration, home, saved positions
                push = push_rate = False
                with HUB.sim_lock:
                    if "rate" in d:
                        push_rate = True
                        HUB.sim.set_rate(d["rate"])
                    if "stick_speed" in d:
                        HUB.sim.set_stick_speed(d["stick_speed"])
                    if "move_speed" in d:
                        HUB.sim.set_move_speed(d["move_speed"])
                    if "tool" in d:
                        HUB.sim.set_tool(d["tool"])
                    if "replay" in d:
                        r = d["replay"]
                        HUB.sim.toggle_replay() if r == "toggle" else (HUB.sim.start_replay() if r else HUB.sim.stop_replay())
                    if "model" in d:
                        HUB.sim.set_model(d["model"], bool(d.get("patch")))
                    if d.get("save_here"):
                        if not HUB.sim.save_here():
                            return self._json(409, {"error": "the saved list is full (20 poses)"})
                        HUB.cell.saved_magnet = (HUB.cell.saved_magnet + [HUB.cell.magnet])[:len(HUB.sim.saved)]
                    if d.get("home"):
                        HUB.sim.go_home()
                    if d.get("clear_saved"):
                        HUB.sim.clear_saved()
                    if "calibration" in d:
                        c = d["calibration"]
                        if not isinstance(c, dict):
                            raise ValueError("calibration must be an object")
                        HUB.sim.set_calibration(c.get("jointLimits"), c.get("jointHomes"))
                        HUB.cal_source = "set by hand"
                        push = True
                if push:
                    HUB.push_calibration()
                    HUB._link_cal()
                if push_rate:
                    HUB.push_speed()
                return self._json(200, {"ok": True, "sim": HUB._sim_snapshot()})
            if path == "/api/shutdown":         # lets launch.py replace an old hub with the current code (this computer only)
                if not self._is_local():
                    return self._json(403, {"error": "forbidden"})
                threading.Thread(target=HTTPD.shutdown, daemon=True).start()
                return self._json(200, {"ok": True})
            if path == "/api/points":           # points to move between: set | here | enable | go | loop | stop
                try:
                    return self._json(200, HUB.points_action(d))
                except (ValueError, TypeError) as e:
                    return self._json(400, {"error": str(e)})
                except RuntimeError as e:
                    return self._json(409, {"error": str(e)})
            if path == "/api/ask":              # plain-language task: home grip first, then the best-matching sequence
                try:
                    HUB.ask(d.get("request", ""))
                except ValueError as e:
                    return self._json(400, {"error": str(e)})
                except RuntimeError as e:
                    return self._json(409, {"error": str(e)})
                return self._json(200, {"ok": True})
            if path == "/api/world":            # the electromagnet and the keys (simulation only: nothing is sent to the arm)
                with HUB.sim_lock:
                    if d.get("reset"):
                        HUB.cell.reset()
                    if "magnet" in d:
                        HUB.cell.toggle() if d["magnet"] == "toggle" else HUB.cell.set_magnet(bool(d["magnet"]))
                    snap = HUB.cell.snapshot()
                return self._json(200, {"ok": True, "world": snap})
            if path == "/api/service":
                ok, msg = HUB.service_action(str(d.get("name", "")), str(d.get("action", "")))
                return self._json(200 if ok else 409, {"ok": ok, "message": msg})
            return self._json(404, {"error": "not found"})
        except (ValueError, TypeError) as e:
            return self._json(400, {"error": f"bad request: {e}"})


def lan_ip():
    """This computer's address on the local network (the one a phone on the same WiFi can reach)."""
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sk:
            sk.connect(("10.255.255.255", 1))          # no packet is sent
            return sk.getsockname()[0]
    except OSError:
        return "127.0.0.1"


def main():
    global HUB, HTTPD
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--server", default="http://127.0.0.1:8000", help="the local input server")
    ap.add_argument("--no-open", action="store_true", help="do not open the browser")
    ap.add_argument("--lan", action="store_true",
                    help="also serve other devices on the network (a phone), which need the key printed in the link; see launch.py")
    ap.add_argument("--send-speed", action="store_true",
                    help="also send the damper to the arm as maxSpeed")
    args = ap.parse_args()
    global LAN_TOKEN
    HUB = Hub(args.server, send_speed=args.send_speed)
    bind = "127.0.0.1"
    if args.lan:
        tf = ROOT / ".hub_token"
        try:
            LAN_TOKEN = tf.read_text().strip()
        except OSError:
            LAN_TOKEN = ""
        if len(LAN_TOKEN) < 12:
            LAN_TOKEN = secrets.token_urlsafe(12)
            try:
                tf.write_text(LAN_TOKEN)
            except OSError:
                pass
        bind = "0.0.0.0"
        HUB.phone_url = f"http://{lan_ip()}:{args.port}/?key={LAN_TOKEN}"
    try:
        httpd = ThreadingHTTPServer((bind, args.port), Handler)
    except OSError as e:
        raise SystemExit(f"Cannot listen on {bind}:{args.port} ({e}). Is the hub already running?")
    httpd.daemon_threads = True
    HTTPD = httpd
    HUB.start()
    url = f"http://127.0.0.1:{args.port}"
    print(f"Robot arm hub on {url}  (output starts SAFE; Ctrl+C to stop)")
    if HUB.phone_url:
        print(f"On your phone (same WiFi): {HUB.phone_url}", flush=True)
    if not args.no_open:
        threading.Timer(0.8, lambda: webbrowser.open(url)).start()
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        HUB.shutdown()
        httpd.server_close()


if __name__ == "__main__":
    main()
