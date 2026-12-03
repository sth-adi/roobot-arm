"""dashboard/interface.py: the front door between the page and the AI/job layers (placeholder contract)."""
import json
import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "dashboard"))
sys.path.insert(0, os.path.join(ROOT, "sim"))
import assistant as AS  # noqa: E402
import interface as I  # noqa: E402
import test_jobs as TJ  # noqa: E402  (its Arm and store helpers)


def door(arm=None, decide=None, **kw):
    arm = arm or TJ.Arm()
    return I.Frontdoor(TJ.store(), arm, lambda: dict(arm.pose), decide=decide, **kw), arm


def said(text):
    return {"v": 1, "id": "r1", "text": text}


def finish(f):
    return f.runner.wait(10)


class Buttons(unittest.TestCase):
    def test_a_button_runs_without_the_ai_or_a_confirmation(self):
        called = []
        f, arm = door(decide=lambda *a: called.append(1))
        r = f.request({"v": 1, "id": "b", "action": "fetch", "key": 2})
        self.assertEqual((r["kind"], r["by"], called), ("started", "button", []))
        self.assertEqual(finish(f)["status"], "done")
        self.assertEqual(f.state()["keys"]["2"], "tray")

    def test_stop_is_immediate_even_with_nothing_running(self):
        f, arm = door()
        r = f.request({"action": "stop"})
        self.assertEqual(r["kind"], "stopped")
        self.assertGreaterEqual(arm.stops, 1)

    def test_busy_arm_refuses_a_second_job_with_the_reason(self):
        import threading
        gate = threading.Event()
        f, arm = door(arm=TJ.Arm(block=gate))
        f.request({"action": "fetch", "key": 1})
        r = f.request({"action": "fetch", "key": 2})
        self.assertEqual((r["kind"], r["error"]["code"]), ("error", "BUSY"))
        gate.set()
        finish(f)

    def test_key_already_where_it_would_go_is_an_answer_not_a_movement(self):
        f, arm = door()
        f.request({"action": "fetch", "key": 2})
        finish(f)
        r = f.request({"action": "fetch", "key": 2})
        self.assertEqual((r["kind"], arm.ran.count("down to the key:grab")), ("answer", 1))
        self.assertIn("already on the tray", r["message"])
        r = f.request({"action": "return", "key": 3})
        self.assertIn("already in its box", r["message"])

    def test_a_box_not_taught_says_what_to_do_and_nothing_moves(self):
        f, arm = door()
        f.store.data["boxes"]["3"] = None
        r = f.request({"action": "fetch", "key": 3})
        self.assertEqual((r["kind"], r["error"]["code"], arm.ran), ("error", "NOT_TAUGHT", []))
        self.assertIn("Box 3", r["message"])

    def test_a_failed_job_marks_the_key_unknown(self):
        f, arm = door(arm=TJ.Arm(fail={"across to tray": ["BACKEND_OFFLINE"]}))
        f.request({"action": "fetch", "key": 1})
        self.assertEqual(finish(f)["status"], "failed")
        self.assertEqual(f.state()["keys"]["1"], "unknown")
        self.assertIn("somewhere unknown", f.describe())

    def test_where_each_key_is_survives_a_restart(self):
        import boxes as B
        f, arm = door()
        f.request({"action": "fetch", "key": 2})
        finish(f)
        self.assertEqual(f.state()["keys"], {"1": "box", "2": "tray", "3": "box"})
        reopened = B.Store(f.store.path)                               # a fresh Store on the same file, as a restarted server would make
        self.assertEqual(reopened.get_keys(), {"1": "box", "2": "tray", "3": "box"})
        g = I.Frontdoor(reopened, arm, lambda: dict(arm.pose))          # a brand-new front door, as a restarted server would make
        r = g.request({"action": "fetch", "key": 2})                   # it still knows key 2 is already on the tray
        self.assertIn("already on the tray", r["message"])

    def test_a_key_location_can_be_corrected_by_hand(self):
        f, arm = door()
        r = f.teach({"action": "key", "which": 2, "where": "tray"})
        self.assertEqual((r["ok"], r["keys"]["2"]), (True, "tray"))
        self.assertEqual(f.state()["keys"]["2"], "tray")
        r = f.request({"action": "fetch", "key": 2})                   # the correction is respected: no movement
        self.assertEqual(r["kind"], "answer")
        self.assertEqual(f.teach({"action": "key", "which": 2, "where": "sometimes"})["ok"], False)
        self.assertEqual(f.teach({"action": "key", "which": 9, "where": "tray"})["ok"], False)

    def test_correcting_a_key_is_refused_while_a_job_runs(self):
        import threading
        gate = threading.Event()
        f, arm = door(arm=TJ.Arm(block=gate))
        f.request({"action": "fetch", "key": 1})
        r = f.teach({"action": "key", "which": 2, "where": "tray"})
        self.assertEqual(r["error"]["code"], "BUSY")
        gate.set()
        finish(f)


class FreeText(unittest.TestCase):
    def decide_fetch2(self, text, state):
        return {"action": "fetch_key", "key": 2, "by": "groq", "model": "m", "ms": 5, "raw": "{}"}

    def test_text_motion_is_confirmed_first_and_nothing_moves_yet(self):
        f, arm = door(decide=self.decide_fetch2)
        r = f.request(said("get me the second key"))
        self.assertEqual((r["kind"], r["by"], r["heard"]), ("confirm", "groq", "get me the second key"))
        self.assertTrue(r["token"])
        self.assertEqual(arm.ran, [])
        self.assertNotIn("model", r["action"])

    def test_yes_by_token_or_spoken_word_starts_the_job(self):
        for how in ("token", "word"):
            f, arm = door(decide=self.decide_fetch2)
            c = f.request(said("fetch two"))
            r = f.request({"confirm": c["token"]}) if how == "token" else f.request(said("yes please"))
            self.assertEqual(r["kind"], "started", how)
            self.assertEqual(finish(f)["status"], "done")

    def test_no_cancels(self):
        f, arm = door(decide=self.decide_fetch2)
        f.request(said("fetch two"))
        r = f.request(said("no"))
        self.assertEqual((r["kind"], arm.ran), ("answer", []))
        self.assertIn("Cancelled", r["message"])

    def test_the_wrong_token_or_a_late_answer_is_refused(self):
        now = [0.0]
        f, arm = door(decide=self.decide_fetch2, clock=lambda: now[0])
        c = f.request(said("fetch two"))
        self.assertEqual(f.request({"confirm": "zzzzzz"})["error"]["code"], "NOTHING_PENDING")
        now[0] = 100.0
        self.assertEqual(f.request({"confirm": c["token"]})["error"]["code"], "NOTHING_PENDING")
        self.assertEqual(arm.ran, [])

    def test_yes_with_nothing_pending_goes_to_the_ai_like_any_text(self):
        seen = []
        f, arm = door(decide=lambda t, s: seen.append(t) or {"action": "ask", "question": "Which key?", "by": "keywords"})
        r = f.request(said("yes"))
        self.assertEqual((r["kind"], seen), ("question", ["yes"]))

    def test_stop_by_text_needs_no_confirmation(self):
        f, arm = door(decide=lambda t, s: {"action": "stop", "by": "keywords"})
        self.assertEqual(f.request(said("stop"))["kind"], "stopped")

    def test_confirmation_can_be_turned_off(self):
        f, arm = door(decide=self.decide_fetch2, confirm_text=False)
        self.assertEqual(f.request(said("fetch two"))["kind"], "started")
        finish(f)

    def test_the_ai_gets_the_arm_state(self):
        seen = []
        f, arm = door(decide=lambda t, s: seen.append(s) or {"action": "status", "by": "keywords"})
        f.request(said("what is going on"))
        self.assertEqual(set(seen[0]) >= {"busy", "at_home", "keys"}, True)
        self.assertTrue(seen[0]["at_home"])

    def test_real_decide_without_a_key_still_works_by_words(self):
        saved = AS.AG.api_key
        AS.AG.api_key = lambda: ""
        try:
            f, arm = door()
            r = f.request(said("get me the second key"))
        finally:
            AS.AG.api_key = saved
        self.assertEqual((r["kind"], r["action"], r["by"]), ("confirm", {"action": "fetch_key", "key": 2, "reason": "keyword match"}, "keywords"))

    def test_an_unclear_request_is_a_question(self):
        saved = AS.AG.api_key
        AS.AG.api_key = lambda: ""
        try:
            f, arm = door()
            r = f.request(said("get me a key"))
        finally:
            AS.AG.api_key = saved
        self.assertEqual(r["kind"], "question")


class Page(unittest.TestCase):
    def test_the_pages_current_buttons_get_a_question_not_a_guess(self):
        f, arm = door()
        r = f.request({"command": "request_key"})
        self.assertEqual((r["kind"], arm.ran), ("question", []))

    def test_bad_requests_are_error_replies(self):
        f, arm = door()
        for bad in (None, {}, {"text": ""}, {"action": "explode"}, {"confirm": 5}):
            r = f.request(bad)
            self.assertEqual((r["kind"], r["error"]["code"]), ("error", "BAD_REQUEST"), repr(bad))

    def test_status_describes_the_arm_in_words(self):
        f, arm = door()
        r = f.request({"action": "status"})
        self.assertEqual(r["kind"], "answer")
        self.assertIn("key 2 in its box", r["message"])

    def test_http_shapes(self):
        f, arm = door()
        code, r = I.handle_http(f, "POST", "/request", json.dumps({"id": "h", "action": "fetch", "key": 1}).encode())
        self.assertEqual((code, r["kind"]), (200, "started"))
        finish(f)
        code, j = I.handle_http(f, "GET", "/job")
        self.assertEqual((code, j["status"], j["led"]), (200, "done", "done"))
        self.assertEqual(I.handle_http(f, "GET", "/state")[1]["keys"]["1"], "tray")
        self.assertEqual(I.handle_http(f, "POST", "/stop", b"{}")[1]["kind"], "stopped")
        self.assertEqual(I.handle_http(f, "POST", "/request", b"not json")[0], 400)
        self.assertEqual(I.handle_http(f, "POST", "/request", b'{"text": ""}')[0], 400)
        self.assertEqual(I.handle_http(f, "GET", "/nope")[0], 404)
        self.assertEqual(I.handle_http(door()[0], "GET", "/job")[0], 404)


class Teaching(unittest.TestCase):
    """Setting up the stored coordinates through the front door. Nothing here ever moves the arm."""
    def setUp(self):
        import boxes as B
        import tempfile
        self.arm = TJ.Arm()
        self.f = I.Frontdoor(B.Store(os.path.join(tempfile.mkdtemp(), "b.json")), self.arm, lambda: dict(self.arm.pose))

    def at(self, x, y, z):
        self.arm.pose = {"x": x, "y": y, "z": z, "angle": 0.0}

    def test_an_empty_setup_lists_what_is_missing(self):
        r = self.f.teach({"action": "list"})
        self.assertEqual((r["ready"], r["missing"]), (False, ["box 1", "box 2", "box 3", "tray"]))

    def test_where_and_save_use_the_tip_position_and_never_move_the_arm(self):
        self.assertEqual(self.f.teach({"action": "where"})["pose"]["y"], 250.0)
        self.at(-60, 250, 120)
        r = self.f.teach({"action": "save", "which": 1, "size": {"w": 40, "d": 40, "h": 50}})
        self.assertTrue(r["ok"], r)
        self.assertEqual((r["place"]["x"], r["place"]["z"], r["missing"]), (-60.0, 120.0, ["box 2", "box 3", "tray"]))
        self.assertEqual(self.arm.ran, [])

    def test_everything_taught_makes_it_ready_and_a_fetch_possible(self):
        for which, x, y, z in ((1, -60, 250, 120), (2, 0, 250, 120), (3, 60, 250, 120), ("tray", 0, 180, 60)):
            self.at(x, y, z)
            self.assertTrue(self.f.teach({"action": "save", "which": which, "size": {"w": 40, "d": 40, "h": 40}})["ok"])
        self.at(0, 250, 250)
        self.assertTrue(self.f.teach({"action": "list"})["ready"])
        self.assertEqual(self.f.request({"action": "fetch", "key": 2})["kind"], "started")
        finish(self.f)

    def test_typed_numbers_work_without_a_position_report(self):
        f = I.Frontdoor(self.f.store, TJ.Arm(), lambda: None)
        self.assertTrue(f.teach({"action": "save", "which": 2, "x": 0, "y": 250, "z": 120})["ok"])
        self.assertEqual(f.teach({"action": "save", "which": 3})["error"]["code"], "NO_POSITION")

    def test_bad_places_are_refused_with_the_reason(self):
        self.at(0, 600, 120)
        self.assertIn(self.f.teach({"action": "save", "which": 1})["error"]["code"], ("UNREACHABLE", "OUT_OF_RANGE"))
        self.at(0, 250, 120)
        for bad in ({"which": 9}, {"which": "shelf"}, {"which": 1, "size": {"w": 1}}, {"which": 1, "size": {"w": 1, "d": 1, "h": 1}}):
            self.assertEqual(self.f.teach(dict(bad, action="save"))["ok"], False, repr(bad))
        self.assertEqual(self.f.teach({"action": "dance"})["error"]["code"], "BAD_REQUEST")
        self.assertEqual(self.f.teach(None)["error"]["code"], "BAD_REQUEST")

    def test_saving_is_refused_while_a_job_runs(self):
        import threading
        gate = threading.Event()
        arm = TJ.Arm(block=gate)
        f = I.Frontdoor(self.f.store, arm, lambda: dict(arm.pose))
        f.store.set_box(1, -60, 250, 120)
        f.store.set_tray(0, 180, 60)
        f.request({"action": "fetch", "key": 1})
        self.assertEqual(f.teach({"action": "save", "which": 2, "x": 0, "y": 250, "z": 120})["error"]["code"], "BUSY")
        self.assertTrue(f.teach({"action": "list"})["ok"])                           # reading is always fine
        gate.set()
        finish(f)

    def test_preview_shows_the_route_without_moving(self):
        self.assertEqual(self.f.teach({"action": "preview", "kind": "fetch", "key": 2})["error"]["code"], "NOT_TAUGHT")
        self.f.store.set_box(2, 0, 250, 120, {"w": 40, "d": 40, "h": 50})
        self.f.store.set_tray(0, 180, 60, {"w": 80, "d": 60, "h": 30})
        r = self.f.teach({"action": "preview", "kind": "fetch", "key": 2})
        self.assertTrue(r["ok"])
        self.assertEqual((len(r["steps"]), r["steps"][3]["action"], self.arm.ran), (11, "grab", []))
        self.assertGreater(r["seconds"], 0)
        self.assertFalse(self.f.teach({"action": "preview", "kind": "wave", "key": 2})["ok"])

    def test_home_and_constants(self):
        self.at(0, 240, 240)
        self.assertEqual(self.f.teach({"action": "home"})["home"][:3], [0.0, 240.0, 240.0])
        self.assertEqual(self.f.teach({"action": "constant", "name": "hover_mm", "value": 25})["constants"]["hover_mm"], 25.0)
        self.assertEqual(self.f.teach({"action": "constant", "name": "hover_mm", "value": 5000})["error"]["code"], "OUT_OF_RANGE")
        self.assertEqual(self.f.teach({"action": "constant", "name": "luck", "value": 1})["error"]["code"], "BAD_CONSTANT")

    def test_http_shapes(self):
        self.at(-60, 250, 120)
        code, r = I.handle_http(self.f, "POST", "/teach", json.dumps({"action": "save", "which": 1}).encode())
        self.assertEqual((code, r["ok"]), (200, True))
        self.assertEqual(I.handle_http(self.f, "GET", "/boxes")[1]["missing"], ["box 2", "box 3", "tray"])
        self.assertEqual(I.handle_http(self.f, "GET", "/boxes")[1]["keys"], {"1": "box", "2": "box", "3": "box"})
        code, r = I.handle_http(self.f, "POST", "/teach", json.dumps({"action": "key", "which": 1, "where": "tray"}).encode())
        self.assertEqual((code, r["keys"]["1"]), (200, "tray"))
        self.assertEqual(I.handle_http(self.f, "POST", "/teach", b"{")[0], 400)
        self.assertEqual(I.handle_http(self.f, "POST", "/teach", b'{"action": "save", "which": 9}')[0], 400)


if __name__ == "__main__":
    unittest.main()


class LedSignalTest(unittest.TestCase):
    """GET /arm/led: what Theo's Raspberry Pi reads to drive the ready / working / error lamps."""

    def test_every_job_word_lights_exactly_one_lamp(self):
        import interface as I
        cases = {None: "ready", "waiting": "working", "moving": "working", "done": "ready", "stopped": "ready", "error": "error", "attention": "error"}
        for led, lamp in cases.items():
            job = None if led is None else {"led": led, "status": "x", "step": 1, "of": 2, "message": "m"}
            lamps = I.led_signal(job)["lamps"]
            self.assertEqual([k for k, v in lamps.items() if v], [lamp], led)

    def test_it_never_answers_404_even_before_the_first_job(self):
        import interface as I
        class F:
            def job(self): return None
        code, out = I.handle_http(F(), "GET", "/led")
        self.assertEqual(code, 200)
        self.assertEqual(out["led"], "idle")


class KeyDirectoryTest(unittest.TestCase):
    """The AI (or the keyword fallback) can find a key from a car, colour, registration or customer; code only ever gets 1-3."""

    def setUp(self):
        import boxes as B
        self.d = {k: dict(v) for k, v in B.DEFAULT_DIRECTORY.items()}

    def test_a_description_picks_the_key_it_names(self):
        import assistant as A
        for text, key in [("get me Mr Smith's car", 1), ("the blue golf please", 2), ("bring the key for FG34 HIJ", 2), ("fg34hij", 2), ("key for Patel", 3)]:
            r = A.keyword_decide(text, None, self.d)
            self.assertEqual((r["action"], r["key"]), ("fetch_key", key), text)

    def test_return_wording_still_returns_and_unclear_asks(self):
        import assistant as A
        self.assertEqual(A.keyword_decide("return the red corsa", None, self.d)["action"], "return_key")
        self.assertEqual(A.keyword_decide("bring me a car", None, self.d)["action"], "ask")

    def test_two_keys_matching_equally_is_not_guessed(self):
        import assistant as A
        self.d["2"]["customer"] = "Smith"
        self.assertEqual(A.keyword_decide("the car for Smith", None, self.d)["action"], "ask")

    def test_labels_are_saved_validated_and_never_leave_text(self):
        import boxes as B, tempfile, os
        with tempfile.TemporaryDirectory() as t:
            st = B.Store(os.path.join(t, "b.json"))
            st.set_label(2, car="Tesla", customer="Lee")
            self.assertEqual(B.Store(os.path.join(t, "b.json")).get_directory()["2"]["car"], "Tesla")
            with self.assertRaises(B.StoreError):
                st.set_label(4, car="x")
            with self.assertRaises(B.StoreError):
                st.set_label(1, car="x" * 50)
            with self.assertRaises(B.StoreError):
                st.set_label(1, wheels="4")

    def test_the_confirmation_says_which_car_it_means(self):
        arm = TJ.Arm()
        door = I.Frontdoor(TJ.store(), arm, lambda: dict(arm.pose))        # the real keyword fallback, no AI
        r = door.request({"v": 1, "id": "1", "text": "get the blue golf"})
        self.assertEqual(r["kind"], "confirm")
        self.assertIn("VW Golf", r["message"])


class MultiStepTest(unittest.TestCase):
    """One request made of several parts: confirmed once as a list, run one step at a time, and dropped whole at the first fault."""

    def wait_idle(self, f, timeout=10):
        import time
        end, idle_since = time.time() + timeout, None
        while time.time() < end:                                    # idle for 0.3 s running: between two steps the runner is briefly idle
            if f.queue or f.runner.busy():
                idle_since = None
            elif idle_since is None:
                idle_since = time.time()
            elif time.time() - idle_since >= 0.3:
                return
            time.sleep(0.02)

    def test_it_is_confirmed_once_as_a_list_then_run_in_order(self):
        f, arm = door()
        f.store.set_key(2, "tray")
        r = f.request(said("fetch keys 1 and 3, then put 2 back"))
        self.assertEqual(r["kind"], "confirm")
        for part in ("1. Fetch key 1", "2. Fetch key 3", "3. Return key 2"):
            self.assertIn(part, r["message"])
        self.assertIsNone(f.runner.last)                                      # nothing moved yet
        r = f.request(said("yes"))
        self.assertEqual(r["kind"], "started")
        self.wait_idle(f)
        import time
        end = time.time() + 10
        while time.time() < end and f.state()["keys"] != {"1": "tray", "2": "box", "3": "tray"}:      # between two steps the runner is briefly idle
            time.sleep(0.05)
        self.assertEqual(f.state()["keys"], {"1": "tray", "2": "box", "3": "tray"})
        self.assertEqual([x for x in arm.ran if x.endswith("grab")], ["down to the key:grab"] * 3)                 # fetch 1, fetch 3, and the pick-up from the tray when returning 2

    def test_a_fault_in_one_step_cancels_the_rest(self):
        f, arm = door(arm=TJ.Arm(fail={"down to the key": ["EXE_FAILED", "EXE_FAILED", "EXE_FAILED"]}))
        f.request(said("get key 1 and key 2"))
        f.request(said("yes"))
        self.wait_idle(f)
        self.assertEqual(f.queue, [])
        self.assertEqual(f.state()["keys"]["2"], "box")                      # step 2 never started
        self.assertIn("cancelled", f.runner.last["message"])

    def test_stop_drops_the_waiting_steps(self):
        import threading
        gate = threading.Event()
        f, arm = door(arm=TJ.Arm(block=gate))
        f.request(said("get key 1 and key 2"))
        f.request(said("yes"))
        f.request({"action": "stop"})
        gate.set()
        self.wait_idle(f)
        self.assertEqual(f.queue, [])
        self.assertEqual(f.state()["keys"]["2"], "box")

    def test_a_plan_that_makes_no_sense_starts_nothing(self):
        f, arm = door()
        f.store.set_key(1, "tray")
        r = f.request(said("fetch key 1 and key 2"))
        self.assertEqual((r["kind"], r["error"]["code"]), ("error", "BAD_PLAN"))
        self.assertIsNone(f.runner.last)

    def test_the_ai_can_only_make_a_plan_of_fetch_return_home(self):
        import contract as C2
        C2.validate_action({"action": "plan", "steps": [{"action": "fetch_key", "key": 1}, {"action": "go_home"}]})
        for bad in ([{"action": "fetch_key", "key": 1}], [{"action": "fetch_key", "key": 1}, {"action": "move_by", "dx": 5}],
                    [{"action": "fetch_key", "key": 1}, {"action": "plan", "steps": []}], [{"action": "fetch_key", "key": 1}] * 5,
                    [{"action": "fetch_key", "key": 1}, {"action": "fetch_key", "key": 7}]):
            with self.assertRaises(C2.ContractError):
                C2.validate_action({"action": "plan", "steps": bad})

    def test_one_thing_is_not_split(self):
        import assistant as A
        self.assertEqual(A.keyword_decide("get key 1")["action"], "fetch_key")
        self.assertEqual(A.keyword_decide("fetch 1 then 2 then 3 then 1 then 2")["action"], "ask")


class UncertainFaultTest(unittest.TestCase):
    """After a failure that may have left the arm somewhere unknown, nothing moves until a person presses Recover or It's at home."""

    def setUp(self):
        import lowlevel as LL
        self.LL = LL

    def test_classification(self):
        LL = self.LL
        self.assertFalse(LL.classify_exe_failure(1, "Cannot open COM3").uncertain)
        self.assertEqual(LL.classify_exe_failure(1, "Cannot open COM3").code, "PORT_UNAVAILABLE")
        self.assertFalse(LL.classify_exe_failure(1, "Invalid instructions: unreachable").uncertain)
        e = LL.classify_exe_failure(1, "Timed out waiting for Arduino")
        self.assertTrue(e.uncertain)
        self.assertEqual(e.code, "LINK_FAULT")
        self.assertTrue(LL.classify_exe_failure(3, "something odd").uncertain)

    def test_blocks_then_recovers(self):
        import jobs as J
        import virtual as V
        LL = self.LL
        store = V.demo_store()
        arm = V.VirtualArm()
        real_run = arm.run
        state = {"fail": True}

        def run(steps, job="", on_step=None):
            if state["fail"]:
                state["fail"] = False
                raise LL.BackendError("LINK_FAULT", "The board stopped answering", "", "", uncertain=True)
            return real_run(steps, job, on_step)
        arm.run = run
        r = J.JobRunner(store, arm, arm.get_pose, max_retries=2)
        r.start({"action": "go_home"})
        r.wait()
        self.assertEqual(r.last["status"], "failed")
        self.assertTrue(r.uncertain)
        with self.assertRaises(J.JobError) as cm:
            r.start({"action": "go_home"})
        self.assertEqual(cm.exception.code, "NEEDS_CHECK")
        r.start({"action": "go_home"}, recovery=True)
        r.wait()
        self.assertEqual(r.last["status"], "done")
        self.assertFalse(r.uncertain)
        r.start({"action": "go_home"})
        r.wait()

    def test_frontdoor_flag_buttons_and_led(self):
        import interface as I
        import virtual as V
        LL = self.LL
        arm = V.VirtualArm()
        f = I.Frontdoor(V.demo_store(), arm, arm.get_pose)
        real = arm.run

        def bad(steps, job="", on_step=None):
            arm.run = real
            raise LL.BackendError("LINK_FAULT", "lost", "", "", uncertain=True)
        arm.run = bad
        f.runner.start({"action": "go_home"})
        f.runner.wait()
        self.assertTrue(f.state()["needs_check"])
        self.assertEqual(I.led_signal(f.job(), f.needs_check)["lamps"]["error"], True)
        self.assertEqual(f.request({"v": 1, "id": "a", "action": "go_home"})["kind"], "error")
        self.assertTrue(f.teach({"action": "at_home"})["ok"])
        self.assertFalse(f.state()["needs_check"])
        f.runner.uncertain = True
        self.assertTrue(f.teach({"action": "recover"})["ok"])
        f.runner.wait()
        self.assertFalse(f.state()["needs_check"])


class AiRoleTest(unittest.TestCase):
    """The AI decides how carefully to handle a key from a briefing; code checks it, and the AI never sees a customer's name."""

    def test_the_ai_sees_the_directory_and_the_request(self):
        import boxes as B
        sent = {}
        orig, orig_key = AS._call, AS.AG.api_key
        AS._call = lambda system, user, key, model, timeout=15: (sent.update(system=system, user=user), ({"action": "fetch_key", "key": 2, "care": "normal", "rule": "R5"}, {"model": "m", "ms": 1, "raw": ""}))[1]
        AS.AG.api_key = lambda: "k"
        try:
            d = AS.decide("get Jones's car", {"directory": B.DEFAULT_DIRECTORY})
        finally:
            AS._call, AS.AG.api_key = orig, orig_key
        self.assertIn("Jones", sent["system"])
        self.assertIn("Jones", sent["user"])
        self.assertEqual((d["by"], d["key"]), ("groq", 2))

    def test_code_enforces_gentle_for_a_fragile_key(self):
        a = AS.apply_briefing({"action": "fetch_key", "key": 1, "care": "normal", "rule": "R5"})
        self.assertEqual((a["care"], a["rule"]), ("gentle", "R2"))
        self.assertTrue(a["overrides"])
        b = AS.apply_briefing({"action": "fetch_key", "key": 2, "care": "normal", "rule": "R5"})
        self.assertEqual(b["care"], "normal")
        self.assertNotIn("overrides", b)

    def test_unknown_rule_dropped_and_careful_words_honoured(self):
        a = AS.apply_briefing({"action": "fetch_key", "key": 2, "care": "normal", "rule": "R99"}, "get key 2 slowly please")
        self.assertEqual((a["care"], a["rule"]), ("gentle", "R4"))
        self.assertTrue(any("R99" in n for n in a["overrides"]))

    def test_gentle_makes_the_route_slower(self):
        import routes as R
        import virtual as V
        store = V.demo_store()
        start = {"x": 0.0, "y": 250.0, "z": 250.0, "angle": 0.0}
        fast = R.fetch_route(store, 2, start)
        slow = R.fetch_route(store, 2, start, care="gentle")
        self.assertGreater(slow["seconds"], fast["seconds"])
        self.assertLess(max(s["speed"] for s in slow["steps"]), max(s["speed"] for s in fast["steps"]))

    def test_decision_log_and_endpoint(self):
        import virtual as V
        arm = V.VirtualArm()
        f = I.Frontdoor(V.demo_store(), arm, arm.get_pose)
        f.request({"v": 1, "id": "a", "text": "fetch the focus for Smith gently"})
        code, out = I.handle_http(f, "GET", "/ailog")
        self.assertEqual(code, 200)
        e = out["decisions"][-1]
        self.assertIn("Smith", e["request"])
        self.assertEqual(e["action"]["care"], "gentle")
        self.assertTrue(e["code_changed"])
