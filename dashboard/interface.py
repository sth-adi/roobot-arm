"""The front door: the ONE place a request from the user's page (typed, spoken or a button) turns into something the arm does, and the answers go back.

    page --request--> Frontdoor.request() --parse (contract)--> [AI chooses from the menu: assistant.decide] --> checks --> job runner (jobs.py)
    page <--reply---- immediate: started | confirm | answer | question | stopped | error          page <--status-- Frontdoor.job() (job_status packets)

What it adds around the AI's choice (the AI only ever picks an action from contract.MENU; everything below is code):
  * Buttons (an explicit action) skip the AI. Free text and speech go through it, and a movement it chose is CONFIRMED first ("Fetch key 2?"): a mis-heard
    word must not move the arm. confirm_text=False turns that off. A confirmation lasts 30 s; "yes" / "no" spoken or typed answers it without the AI.
  * Stop is never delayed, never confirmed and never needs the AI.
  * It keeps where each key is (box / tray / unknown) so "fetch key 2" when key 2 is already on the tray is an answer, not a movement. This is
    saved in the box store (boxes.Store.get_keys/set_key), the same file as the coordinates, so it survives a restart of the server.
  * Nothing moves if the box or tray was not taught, or the arm is busy: the person gets the reason, in words.
The HTTP shapes are in handle_http(); every shape is the PLACEHOLDER contract (contract.py): when Terra and Sam say what theirs are, change that file.
"""
import json
import secrets
import threading
import time
import urllib.parse

try:
    import assistant as AS
    import boxes as B
    import contract as C
    import jobs as J
    import routes as R
except ImportError:                                    # imported as dashboard.interface
    from dashboard import assistant as AS, boxes as B, contract as C, jobs as J, routes as R

CONFIRM_TTL_S = 30.0
YES = {"yes", "yeah", "yep", "confirm", "confirmed", "ok", "okay", "go", "proceed", "sure", "affirmative"}
NO = {"no", "nope", "cancel", "abort", "nevermind", "don't", "dont", "negative"}


def _words(text):
    import re
    return re.findall(r"[a-z']+", text.lower())


class Frontdoor:
    def __init__(self, store, sender, get_pose, decide=None, recover=None, on_status=None, confirm_text=True, clock=time.time, max_retries=2, limits=None):
        self.store, self.get_pose, self.decide = store, get_pose, decide or AS.decide
        self.confirm_text, self.clock = confirm_text, clock
        self.on_status_cb = on_status
        self.runner = J.JobRunner(store, sender, get_pose, recover=recover, on_status=self._status, max_retries=max_retries, limits=limits)
        self.pending = None                            # {"token", "action", "heard", "expires"}
        self.current = None                            # {"job", "action"}
        self.queue = []                                # the rest of a multi-part request: validated actions, run one at a time after the current job
        self._qlock = threading.Lock()
        self.last_move = None
        self.ai_log = []                               # recent AI decisions (see _log_decision)

    # ---- the page's requests ----
    def request(self, payload):
        """payload: what the page sent (a dict). Returns a reply (contract.reply). Never raises for a bad request: that is an error reply."""
        try:
            req = C.parse_request(payload)
        except C.ContractError as e:
            return C.reply("", "error", "I did not understand that request: %s." % e, error={"code": "BAD_REQUEST", "title": str(e), "detail": "", "hint": ""})
        rid = req["id"]
        if "confirm" in req or "cancel" in req:
            return self._answer_pending(rid, req.get("confirm") or req.get("cancel"), "confirm" in req)
        if req["action"] is not None:                                          # a button: no AI, no confirmation (the press is the confirmation)
            return self._dispatch(rid, req["action"], "button", "", confirm=False)
        text = req["text"]
        if self.pending and self._clean_pending():
            ws = set(_words(text))
            if ws and len(ws) <= 3 and ws <= YES | {"please", "go", "ahead", "do", "it"}:
                return self._answer_pending(rid, self.pending["token"], True)
            if ws and ws & NO and len(ws) <= 4:
                return self._answer_pending(rid, self.pending["token"], False)
        try:
            direct = C.parse_move_to(text)                                      # "move to x 100 y 250 z 80": the person's numbers, no AI involved
        except C.ContractError as e:
            return C.reply(rid, "question", "%s." % e, heard=text)
        if direct is not None:
            return self._dispatch(rid, direct, "coordinates", text, confirm=self.confirm_text)
        d = self.decide(text, self._state())
        if d.get("action") == "move_to":                                        # the AI never writes coordinates
            d = {"action": "ask", "question": "Say the point yourself, like: move to x 100 y 250 z 80.", "by": d.get("by", "keywords")}
        by = d.pop("by", "keywords")
        self._log_decision(text, d, by)
        for k in ("ai_error", "model", "ms", "raw", "overrides", "sent", "briefing"):
            d.pop(k, None)
        return self._dispatch(rid, d, by, text, confirm=self.confirm_text)

    def _log_decision(self, text, d, by):
        """Every AI decision, with what the AI was shown and what code changed: the evidence that the AI decides things and that code checks it.
        The request is stored as the AI service saw it."""
        try:
            sent = d.get("sent") or text
        except Exception:
            sent = ""
        entry = {"time": time.strftime("%Y-%m-%d %H:%M:%S"), "request": sent, "by": by, "model": d.get("model"), "ms": d.get("ms"),
                 "briefing": d.get("briefing"), "action": {k: v for k, v in d.items() if k in ("action", "key", "care", "rule", "steps", "on", "question")},
                 "reason": d.get("reason"), "code_changed": d.get("overrides") or [], "ai_error": d.get("ai_error")}
        self.ai_log.append(entry)
        del self.ai_log[:-200]

    def decisions(self):
        """The latest AI decisions, newest last (GET /arm/ailog)."""
        return {"ok": True, "decisions": list(self.ai_log)}

    def job(self):
        """The latest job_status packet (or None before the first job)."""
        return self.runner.last

    def state(self):
        return self._state()

    @property
    def needs_check(self):
        return bool(self.runner.uncertain)

    def _begin(self, a, recovery=False):
        """Start a job and make it the current one. The current job is set BEFORE it starts: a fast job can finish before start() returns,
        and _status must already know which action it belongs to (the key's place is recorded there, and the next queued step is chosen)."""
        prev = self.current
        self.current = {"job": None, "action": a}                              # _status adopts the id from the first status of the job
        try:
            job = self.runner.start(a, recovery=True) if recovery else self.runner.start(a)
        except Exception:
            self.current = prev
            raise
        self.current["job"] = job
        return job

    def recover(self):
        """A person pressed Recover: go home by the normal safe route (up to travel height, across, down) from the last pose the computer knows.
        It is the only motion allowed while needs_check is set, and it clears the flag when it finishes cleanly."""
        return self._begin({"action": "go_home"}, recovery=True)

    def at_home(self):
        """A person says they have put the arm at home by hand: the computer's idea of the pose is reset to home and the flag cleared."""
        h = self.store.home()
        setter = getattr(self.runner.sender, "set_pose", None)
        if not setter:
            raise J.JobError("CANNOT_RESET", "This arm cannot be told where it is", "", "Use Recover instead.")
        setter({"x": h[0], "y": h[1], "z": h[2], "angle": 0.0})
        self.runner.uncertain = False

    # ---- decisions ----
    def _state(self):
        pose = None
        try:
            pose = self.get_pose()
        except Exception:
            pass
        home = self.store.home()
        at_home = bool(pose) and abs(pose["x"] - home[0]) < 5 and abs(pose["y"] - home[1]) < 5 and abs(pose["z"] - home[2]) < 5
        keys = self.store.get_keys()
        return {"busy": self.runner.busy(), "at_home": at_home, "holding": any(v == "unknown" for v in keys.values()) and self.runner.busy(),
                "keys": keys, "needs_check": self.needs_check, "directory": self.store.get_directory(), "last_move": self.last_move, "ready": not self.store.missing(), "pose": pose}

    def _clean_pending(self):
        if self.pending and self.clock() > self.pending["expires"]:
            self.pending = None
        return self.pending

    def _answer_pending(self, rid, token, yes):
        p = self._clean_pending()
        if not p or p["token"] != token:
            return C.reply(rid, "error", "There is nothing waiting for an answer (it may have timed out). Please ask again.",
                           error={"code": "NOTHING_PENDING", "title": "No matching question", "detail": "", "hint": ""})
        self.pending = None
        if not yes:
            return C.reply(rid, "answer", "Cancelled. The arm has not moved.", action=p["action"], heard=p["heard"])
        return self._dispatch(rid, p["action"], p["by"], p["heard"], confirm=False)

    def _describe(self, a):
        text = {"fetch_key": "Fetch key %s", "return_key": "Return key %s"}.get(a["action"], "").replace("%s", str(a.get("key", ""))) or J.JobRunner._describe(a)
        if a.get("care") == "gentle" and a["action"] in ("fetch_key", "return_key"):
            text += " gently" + (" (rule %s)" % a["rule"] if a.get("rule") else "")
        if a["action"] in ("fetch_key", "return_key"):                       # say which car that is, so a wrong guess is caught at the confirmation
            e = self.store.get_directory().get(str(a.get("key")), {})
            label = " ".join(x for x in (e.get("colour"), e.get("car")) if x) + (", " + e["reg"] if e.get("reg") else "") + (" (" + e["customer"] + ")" if e.get("customer") else "")
            if label.strip():
                text += " - " + label.strip()
        return text

    def _dispatch(self, rid, a, by, heard, confirm):
        kind = a["action"]
        if kind == "stop":                                                     # never delayed, never confirmed
            self.pending = None
            self.queue = []                                                    # the rest of a multi-part request goes too
            self.runner.stop()
            return C.reply(rid, "stopped", "Stopping. The arm will hold where it is.", action=a, by=by, heard=heard)
        if kind == "ask":
            return C.reply(rid, "question", a["question"], action=a, by=by, heard=heard)
        if kind == "status":
            return C.reply(rid, "answer", self.describe(), action=a, by=by, heard=heard)
        if kind == "plan":
            return self._plan(rid, a, by, heard, confirm)
        if self.runner.busy():
            return C.reply(rid, "error", "The arm is busy. Wait for it to finish, or say stop.", action=a, by=by, heard=heard,
                           error={"code": "BUSY", "title": "The arm is busy", "detail": "", "hint": "Wait, or stop the current job."})
        if kind in ("fetch_key", "return_key"):
            k = str(a["key"])
            where = self.store.get_keys().get(k)
            if kind == "fetch_key" and where == "tray":
                return C.reply(rid, "answer", "Key %s is already on the tray." % k, action=a, by=by, heard=heard)
            if kind == "return_key" and where == "box":
                return C.reply(rid, "answer", "Key %s is already in its box." % k, action=a, by=by, heard=heard)
            try:
                self.store.box(k)
                self.store.tray()
            except B.StoreError as e:
                return C.reply(rid, "error", "%s. %s" % (e.title, e.hint), action=a, by=by, heard=heard,
                               error={"code": e.code, "title": e.title, "detail": e.detail, "hint": e.hint})
        if confirm and (kind != "go_home" or not self._state()["at_home"]):
            tok = secrets.token_hex(3)
            self.pending = {"token": tok, "action": a, "by": by, "heard": heard, "expires": self.clock() + CONFIRM_TTL_S}
            return C.reply(rid, "confirm", "%s? Say yes to go ahead, or no to cancel." % self._describe(a), action=a, by=by, token=tok, heard=heard)
        try:
            job = self._begin(a)
        except (J.JobError, C.ContractError) as e:
            return C.reply(rid, "error", e.args[0], action=a, by=by, heard=heard,
                           error={"code": getattr(e, "code", "BAD_REQUEST"), "title": e.args[0], "detail": getattr(e, "detail", ""), "hint": getattr(e, "hint", "")})
        if kind == "move_by":
            self.last_move = {k: a[k] for k in ("dx", "dy", "dz")}
        return C.reply(rid, "started", "%s: started." % self._describe(a), action=a, job=job, by=by, heard=heard)

    # ---- a request made of several parts ("fetch 1 and 3, then put 2 back") ----
    def _check_plan(self, steps):
        """None when the steps make sense one after the other from where the keys are now, else a sentence saying which step does not. Nothing runs
        from a plan that fails here, and the same checks (taught boxes, tray) the single request does are made for every key first."""
        where = self.store.get_keys()
        for i, st in enumerate(steps, 1):
            if st["action"] == "go_home":
                continue
            k = str(st["key"])
            if st["action"] == "fetch_key" and where.get(k) == "tray":
                return "Step %d: key %s would already be on the tray by then." % (i, k)
            if st["action"] == "return_key" and where.get(k) == "box":
                return "Step %d: key %s would already be in its box by then." % (i, k)
            if where.get(k) == "unknown":
                return "Step %d: I am not sure where key %s is. Check it and update it in Training mode first." % (i, k)
            where[k] = "tray" if st["action"] == "fetch_key" else "box"
            try:
                self.store.box(k)
                self.store.tray()
            except B.StoreError as e:
                return "Step %d: %s. %s" % (i, e.title, e.hint)
        return None

    def _plan(self, rid, a, by, heard, confirm):
        steps = a["steps"]
        if self.runner.busy():
            return C.reply(rid, "error", "The arm is busy. Wait for it to finish, or say stop.", action=a, by=by, heard=heard,
                           error={"code": "BUSY", "title": "The arm is busy", "detail": "", "hint": "Wait, or stop the current job."})
        problem = self._check_plan(steps)
        if problem:
            return C.reply(rid, "error", "I did not start any of it. " + problem, action=a, by=by, heard=heard,
                           error={"code": "BAD_PLAN", "title": problem, "detail": "", "hint": "Nothing moved."})
        listing = "; ".join("%d. %s" % (i, self._describe(st)) for i, st in enumerate(steps, 1))
        if confirm:
            tok = secrets.token_hex(3)
            self.pending = {"token": tok, "action": a, "by": by, "heard": heard, "expires": self.clock() + CONFIRM_TTL_S}
            return C.reply(rid, "confirm", "%d steps, one after the other: %s. Say yes to go ahead, or no to cancel." % (len(steps), listing),
                           action=a, by=by, token=tok, heard=heard)
        first = steps[0]
        self.queue = list(steps[1:])                                            # before the first job starts: if it finishes at once, the next step must be there
        try:
            job = self._begin(first)
        except (J.JobError, C.ContractError) as e:
            self.queue = []
            return C.reply(rid, "error", e.args[0], action=a, by=by, heard=heard,
                           error={"code": getattr(e, "code", "BAD_REQUEST"), "title": e.args[0], "detail": getattr(e, "detail", ""), "hint": getattr(e, "hint", "")})
        return C.reply(rid, "started", "Step 1 of %d: %s. %d more will follow." % (len(steps), self._describe(first), len(steps) - 1), action=a, job=job, by=by, heard=heard)

    def _advance(self, finished_job):
        """Called when a job ends: the next queued step starts only after a clean finish; any fault or stop drops the rest, so the arm is never
        sent on from a place the plan did not expect."""
        t = self.runner.thread
        if t is not None:
            t.join(10)
        with self._qlock:
            if not self.queue:
                return
            last = self.runner.last or {}
            if last.get("status") != "done" or last.get("job") != finished_job:
                dropped, self.queue = len(self.queue), []
                self.runner._emit(finished_job, last.get("status") or "failed", last.get("step"), last.get("of"),
                                  "%s The remaining %d step(s) of the request were cancelled." % (last.get("message") or "", dropped), last.get("error"))
                return
            nxt = self.queue.pop(0)
        try:
            self._begin(nxt)
        except (J.JobError, C.ContractError):
            self.queue = []

    # ---- setting up: what the stored coordinates are, and how they get there ----
    def boxes(self):
        """Everything saved about the workspace, and what is still missing."""
        st = self.store
        return {"ok": True, "boxes": {k: v for k, v in st.data["boxes"].items()}, "tray": st.data["tray"], "home": st.home(), "constants": st.constants(),
                "keys": st.get_keys(), "directory": st.get_directory(), "missing": st.missing(), "ready": not st.missing(), "pose": self._pose()}

    def _pose(self):
        try:
            p = self.get_pose()
        except Exception:
            return None
        return {k: p[k] for k in ("x", "y", "z", "angle")} if isinstance(p, dict) and all(k in p for k in ("x", "y", "z", "angle")) else None

    def teach(self, d):
        """Set up the stored coordinates. d["action"]:
            where                       where the arm's tip is now
            save   which: 1|2|3|"tray", optional size {w,d,h} (mm), optional x,y,z (else where the tip is now): the pick-up point of that place
            home                        the tip's pose now becomes the home pose
            constant name, value        one of the tuning numbers (clearance, hover, lift, approach pitch, speed)
            key    which: 1|2|3, where: "box"|"tray"|"unknown"   correct where a key is believed to be (e.g. after it was moved by hand)
            preview kind: fetch|return, key   the route as a dry run, nothing moves
            list                        everything saved (same as GET /boxes)
        Returns {"ok": true, ...} or {"ok": false, "message", "error": {code, title, detail, hint}}. Never moves the arm."""
        def fail(code, title, detail="", hint=""):
            return {"ok": False, "message": "%s. %s" % (title, hint) if hint else title, "error": {"code": code, "title": title, "detail": detail, "hint": hint}}
        if not isinstance(d, dict):
            return fail("BAD_REQUEST", "The request must be a JSON object")
        act = d.get("action")
        if act in ("save", "home", "constant", "key", "label") and self.runner.busy():
            return fail("BUSY", "The arm is busy", "", "Wait for the job to finish, or stop it, before changing what is saved.")
        try:
            if act in ("recover", "at_home"):
                if self.runner.busy():
                    return fail("BUSY", "The arm is busy", "", "Stop it first.")
                if act == "recover":
                    return {"ok": True, "job": self.recover(), "message": "Going home from the last known position."}
                self.at_home()
                return {"ok": True, "message": "Noted: the arm is at home. Moves are allowed again."}
            if act == "list":
                return self.boxes()
            if act == "where":
                p = self._pose()
                return {"ok": True, "pose": p} if p else fail("NO_POSITION", "The arm's position is not known", "", "Wait for the arm's first position report.")
            if act == "preview":
                kind, key, p = d.get("kind"), d.get("key"), self._pose()
                if kind not in ("fetch", "return"):
                    return fail("BAD_REQUEST", "kind must be fetch or return")
                key = C.validate_action({"action": "fetch_key", "key": key})["key"]
                r = (R.fetch_route if kind == "fetch" else R.return_route)(self.store, key, p, None)
                return {"ok": True, "seconds": round(r["seconds"], 1), "steps": [{k: st[k] for k in ("label", "x", "y", "z", "speed") if k in st} | ({"action": st["action"]} if "action" in st else {}) for st in r["steps"]]}
            if act == "save":
                which = d.get("which")
                which = "tray" if which == "tray" else str(C.validate_action({"action": "fetch_key", "key": which})["key"])
                if all(k in d for k in ("x", "y", "z")):
                    pose = {"x": d["x"], "y": d["y"], "z": d["z"]}
                else:
                    p = self._pose()
                    if not p:
                        return fail("NO_POSITION", "The arm's position is not known", "", "Give x, y and z, or wait for the arm's first position report.")
                    pose = p
                place = self.store.teach(which, pose, d.get("size"))
                return {"ok": True, "which": which, "place": place, "missing": self.store.missing(), "message": "Saved %s at (%.0f, %.0f, %.0f)." % (
                    "the tray" if which == "tray" else "box " + which, place["x"], place["y"], place["z"])}
            if act == "home":
                p = self._pose()
                if not p:
                    return fail("NO_POSITION", "The arm's position is not known", "", "Wait for the arm's first position report.")
                self.store.set_home(p["x"], p["y"], p["z"], p["angle"])
                return {"ok": True, "home": self.store.home(), "message": "Home saved."}
            if act == "constant":
                self.store.set_constant(d.get("name"), d.get("value"))
                return {"ok": True, "constants": self.store.constants(), "message": "%s saved." % d.get("name")}
            if act == "label":
                which = str(C.validate_action({"action": "fetch_key", "key": d.get("which")})["key"])
                self.store.set_label(which, **{f: d[f] for f in B.DIRECTORY_FIELDS if f in d})
                return {"ok": True, "directory": self.store.get_directory(), "message": "Label for key %s saved." % which}
            if act == "key":
                which = str(C.validate_action({"action": "fetch_key", "key": d.get("which")})["key"])
                where = d.get("where")
                self.store.set_key(which, where)
                return {"ok": True, "keys": self.store.get_keys(), "message": "Key %s is now recorded as %s." % (which, where)}
        except B.StoreError as e:
            return fail(e.code, e.title, e.detail, e.hint)
        except R.RouteError as e:
            return fail(e.code, e.title, e.detail, e.hint)
        except J.JobError as e:
            return fail(e.code, e.title, e.detail, e.hint)
        except C.ContractError as e:
            return fail("BAD_REQUEST", str(e))
        return fail("BAD_REQUEST", "action must be one of recover, at_home, where, save, home, constant, key, label, preview, list")

    def describe(self):
        st = self._state()
        keys = ", ".join("key %s %s" % (k, {"box": "in its box", "tray": "on the tray"}.get(v, "somewhere unknown")) for k, v in sorted(st["keys"].items()))
        last = self.runner.last
        if st["busy"] and last:
            return "Working: %s (step %s of %s). %s." % (last.get("message") or last["status"], last.get("step"), last.get("of"), keys.capitalize())
        tail = ""
        if last and last["status"] in ("failed", "stopped"):
            tail = " The last job %s: %s." % (last["status"], last["message"])
        missing = self.store.missing()
        if missing:
            tail += " Not set up yet: %s." % ", ".join(missing)
        return "%s, %s.%s" % ("At home" if st["at_home"] else "Idle", keys, tail)

    # ---- what happened to the job (called from the job thread) ----
    def _status(self, p):
        cur = self.current
        if cur and cur["job"] is None:                                         # the first status of the job just started is its "queued"
            cur["job"] = p["job"]
        if cur and p["job"] == cur["job"] and p["status"] in ("done", "failed", "stopped"):
            a = cur["action"]
            if a["action"] in ("fetch_key", "return_key"):
                k = str(a["key"])
                if p["status"] == "done":
                    self.store.set_key(k, "tray" if a["action"] == "fetch_key" else "box")
                else:                                                          # the key may be anywhere: do not guess
                    self.store.set_key(k, "unknown")
        if self.on_status_cb:
            try:
                self.on_status_cb(p)
            except Exception:
                pass
        if self.queue and cur and p["job"] == cur["job"] and p["status"] in ("done", "failed", "stopped"):
            threading.Thread(target=self._advance, args=(p["job"],), daemon=True).start()


def led_signal(job, needs_check=False):
    """What a light panel needs, from the latest job (None before the first one): the contract's "led" word plus the three lamps
    (ready / working / error) Theo's Raspberry Pi drives. done, stopped and "nothing yet" are READY; waiting and moving are WORKING;
    error and attention (a person is needed) are ERROR. A client that cannot reach this at all should show ERROR itself."""
    led = "attention" if needs_check else (job["led"] if job else "idle")
    lamps = {"ready": led in ("idle", "done", "stopped"), "working": led in ("waiting", "moving"), "error": led in ("error", "attention")}
    return {"led": led, "lamps": lamps, "status": job["status"] if job else "idle", "step": job["step"] if job else 0,
            "of": job["of"] if job else 0, "message": job["message"] if job else "", "needs_check": bool(needs_check)}


def handle_http(front, method, path, body=b""):
    """The placeholder HTTP face, as a pure function so any server can mount it: returns (status code, dict).
        POST /request   {contract request} -> reply            GET /job    -> latest job_status (404 before the first job)    GET /led -> the three lamps (never 404)
        POST /stop      {}                 -> reply            GET /state  -> {"busy", "at_home", "keys", "ready", ...}
        POST /teach     {"action": where|save|home|constant|preview|list, ...} -> {"ok", ...}   GET /boxes -> what is saved and what is missing"""
    route = urllib.parse.urlsplit(path).path
    if (method, route) == ("POST", "/request"):
        try:
            data = json.loads(body or b"{}")
        except ValueError:
            return 400, C.reply("", "error", "The request is not valid JSON.", error={"code": "BAD_JSON", "title": "Not JSON", "detail": "", "hint": ""})
        r = front.request(data)
        return (400 if r["kind"] == "error" and (r["error"] or {}).get("code") == "BAD_REQUEST" else 200), r
    if (method, route) == ("POST", "/stop"):
        return 200, front.request({"action": "stop"})
    if (method, route) == ("GET", "/job"):
        j = front.job()
        return (200, j) if j else (404, {"error": "no job yet"})
    if (method, route) == ("GET", "/led"):
        return 200, led_signal(front.job(), getattr(front, "needs_check", False))
    if (method, route) == ("GET", "/ailog"):
        return 200, front.decisions()
    if (method, route) == ("GET", "/state"):
        return 200, front.state()
    if (method, route) == ("GET", "/boxes"):
        return 200, front.boxes()
    if (method, route) == ("POST", "/teach"):
        try:
            data = json.loads(body or b"{}")
        except ValueError:
            return 400, {"ok": False, "message": "The request is not valid JSON.", "error": {"code": "BAD_JSON", "title": "Not JSON", "detail": "", "hint": ""}}
        r = front.teach(data)
        return (200 if r["ok"] else 409 if r["error"]["code"] == "BUSY" else 400), r
    return 404, {"error": "not found"}
