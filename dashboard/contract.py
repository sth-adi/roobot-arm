"""The wire contract between the user's page (index.html, Terra's) and the AI layer, in ONE place. PLACEHOLDER: nobody has told us the real format.

Everything inside the hub uses the shapes made here; if the page's real format turns out different, change parse_request() (and job_status()
if its status format differs) and nothing else.

Inbound (page -> us), the placeholder:
    {"v": 1, "id": "client-made id", "text": "get me the second key"}          free text, typed or transcribed: the AI chooses
    {"v": 1, "id": "...", "action": "fetch", "key": 2}                         a button press: no AI is involved
    {"command": "request_key"}                                                  what the page sends today (see LEGACY)
Outbound (us -> page), the placeholder:
    {"v": 1, "job": "7f3a", "status": "queued|running|done|failed|stopped", "step": 3, "of": 8, "message": "...", "error": null, "led": "moving"}

The AI's answer, and the only things it can ask for (validate_action refuses everything else):
    fetch_key(key 1-3), return_key(key 1-3), go_home, stop, magnet(on), status, move_by(dx, dy, dz; small, never for keys), ask(question)
It never writes coordinates, angles or packets: code does the maths after this point.
move_to(x, y, z[, angle]) is the one action with absolute coordinates. It is NOT in the AI's menu: the numbers come from the person's own words
(parse_move_to below, or a button/page sending them) and the front door refuses it if the AI ever returns it.
"""
import math
import re

VERSION = 1
STATUSES = ("queued", "running", "done", "failed", "stopped")
KEYS = (1, 2, 3)
MOVE_MAX_MM = 100.0                        # same limit as dashboard/preflight.py: per command, total distance
MAX_TEXT = 500
MENU = ("fetch_key", "return_key", "go_home", "stop", "magnet", "status", "move_by", "ask", "plan")   # what the AI may choose
ACTIONS = MENU + ("move_to",)                                                                   # what validate_action accepts (move_to: person's numbers only)
MOVE_TO_XY_MAX = 600.0                     # |x| and y within this many mm of the base; the planner then checks real reach and joint limits
MOVE_TO_Z = (10.0, 500.0)                  # tip height above the table; same 10 mm floor as dashboard/preflight.py
CARE = ("normal", "gentle")                          # how carefully a key is handled; gentle slows the route (routes.CARE_FACTOR)
PLAN_MAX_STEPS = 4
PLAN_ACTIONS = ("fetch_key", "return_key", "go_home")      # the only things a multi-part request may be made of
# The SECOND menu: what the AI may pick when a step fails (see jobs.py). Code does the maths for each one; the AI never writes a coordinate.
RECOVERY_MENU = ("retry_step", "lift_to_safe_height", "go_home", "release_magnet", "ask_person", "stop")
# PLACEHOLDER hint for the LEDs (Sam's side): which state to show. Nobody has said whether the LEDs follow our status or the arm's own state.
LED = {"queued": "waiting", "running": "moving", "done": "done", "failed": "error", "stopped": "stopped"}

# The page as it is today sends these (names from index.html and server.py disagree: it sends request_key, the server accepts collect_keys).
# Both spellings mean "fetch" / "return" without saying which key, so the answer is a question, not a guess.
LEGACY = {"request_key": "fetch_key", "collect_keys": "fetch_key", "return_key": "return_key", "return_keys": "return_key", "home": "go_home", "stop": "stop"}


class ContractError(ValueError):
    """A request or an AI answer that does not fit the contract. The text is safe to show to the person."""


def _key(v):
    if isinstance(v, str) and v.strip().isdigit():
        v = int(v)
    if isinstance(v, float) and v.is_integer():
        v = int(v)
    if isinstance(v, bool) or not isinstance(v, int) or v not in KEYS:
        raise ContractError("key must be 1, 2 or 3")
    return v


def _num(v, name):
    if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v):
        raise ContractError("%s must be a number" % name)
    return float(v)


def validate_action(a):
    """A clean copy of an action dict, or ContractError. Only the fields each action needs are kept (anything else the AI added is dropped)."""
    if not isinstance(a, dict):
        raise ContractError("the answer is not an object")
    act = a.get("action")
    if act not in ACTIONS:
        raise ContractError("unknown action %r" % (act,))
    out = {"action": act}
    if act in ("fetch_key", "return_key"):
        out["key"] = _key(a.get("key"))
        if a.get("care") in CARE:
            out["care"] = a["care"]
        if isinstance(a.get("rule"), str) and a["rule"].strip():
            out["rule"] = a["rule"].strip()[:8]
    elif act == "magnet":
        if not isinstance(a.get("on"), bool):
            raise ContractError("magnet needs on: true or false")
        out["on"] = a["on"]
    elif act == "move_by":
        d = [_num(a.get(k, 0), k) for k in ("dx", "dy", "dz")]
        if math.sqrt(sum(v * v for v in d)) > MOVE_MAX_MM:
            raise ContractError("a nudge is at most %d mm in total" % MOVE_MAX_MM)
        out.update(dx=d[0], dy=d[1], dz=d[2])
    elif act == "plan":
        steps = a.get("steps")
        if not isinstance(steps, list) or not 2 <= len(steps) <= PLAN_MAX_STEPS:
            raise ContractError("a plan has 2 to %d steps" % PLAN_MAX_STEPS)
        clean = []
        for st in steps:
            if not isinstance(st, dict) or st.get("action") not in PLAN_ACTIONS:
                raise ContractError("a plan step must be one of %s" % (PLAN_ACTIONS,))
            clean.append(validate_action(st))
        out["steps"] = clean
    elif act == "move_to":
        x, y, z = (_num(a.get(k), k) for k in ("x", "y", "z"))
        if abs(x) > MOVE_TO_XY_MAX or abs(y) > MOVE_TO_XY_MAX:
            raise ContractError("x and y must be within %d mm of the base" % MOVE_TO_XY_MAX)
        if not MOVE_TO_Z[0] <= z <= MOVE_TO_Z[1]:
            raise ContractError("z must be between %d and %d mm above the table" % MOVE_TO_Z)
        out.update(x=x, y=y, z=z)
        if a.get("angle") is not None:
            ang = _num(a["angle"], "angle")
            if not -180.0 <= ang <= 180.0:
                raise ContractError("angle must be between -180 and 180 degrees")
            out["angle"] = ang
    elif act == "ask":
        q = a.get("question")
        out["question"] = q.strip()[:200] if isinstance(q, str) and q.strip() else "Which key do you mean: 1, 2 or 3?"
    if isinstance(a.get("reason"), str):
        out["reason"] = a["reason"][:200]
    return out


_N = r"([-+]?\d+(?:\.\d+)?)"
_U = r"\s*(mm|millimet\w*|cm|centimet\w*)?"
_VERB = re.compile(r"\b(move|go|goto|send|drive|position|put|take|bring|navigate)\b", re.I)
_TOPIC = re.compile(r"\b(keys?|box(es)?|tray)\b", re.I)
_ANGLE = r"angle|pitch|tilt"
_LABEL = {a: re.compile(r"\b%s\s*(?:=|:|is|at)?\s*%s%s" % (a, _N, _U), re.I) for a in ("x", "y", "z")}
_ANGLE_RE = re.compile(r"\b(?:%s)\s*(?:=|:|is|at)?\s*%s" % (_ANGLE, _N), re.I)
_TRIPLE = re.compile(r"\bto\b[^\d+\-]*\(?\s*%s%s\s*[,; ]\s*%s%s\s*[,; ]\s*%s%s\s*\)?" % ((_N, _U) * 3), re.I)


def _mm(v, unit):
    return float(v) * (10.0 if unit and unit.lower().startswith("c") else 1.0)


def parse_move_to(text):
    """'move to x 100 y 250 z 80' / 'go to (100, 250, 80)' / 'move to 10 25 8 cm' -> a validated move_to action, taken from the person's own
    numbers (millimetres, or cm where written). None when the text is not a go-to-coordinates request (so the AI is asked as usual).
    Raises ContractError (safe to show) when it is one but incomplete or out of range, e.g. only x and y given."""
    if not isinstance(text, str) or _TOPIC.search(text) or not _VERB.search(text):
        return None
    m = _TRIPLE.search(text)
    if m:
        g = m.groups()
        unit = next((u for u in (g[5], g[3], g[1]) if u), None)               # one unit after the last number applies to all three
        x, y, z = (_mm(g[i], g[i + 1] or unit) for i in (0, 2, 4))
        out = {"action": "move_to", "x": x, "y": y, "z": z}
    else:
        found = {}
        for name, rx in _LABEL.items():
            lm = rx.search(text)
            if lm:
                found[name] = (lm.group(1), lm.group(2))
        if not found:
            return None
        if len(found) < 3:
            raise ContractError("I need all three of x, y and z (millimetres) to move to a point; I only heard %s" % ", ".join(k for k in "xyz" if k in found))
        out = {"action": "move_to", **{k: _mm(*found[k]) for k in "xyz"}}
    am = _ANGLE_RE.search(text)
    if am:
        out["angle"] = float(am.group(1))
    out = validate_action(out)
    out["reason"] = "coordinates given by the person"
    return out


def validate_recovery(a):
    """A clean copy of the AI's recovery choice, or ContractError. Only the action and a short reason (and a question for ask_person) survive."""
    if not isinstance(a, dict):
        raise ContractError("the answer is not an object")
    if a.get("action") not in RECOVERY_MENU:
        raise ContractError("unknown recovery action %r" % (a.get("action"),))
    out = {"action": a["action"]}
    if a["action"] == "ask_person":
        q = a.get("question")
        out["question"] = q.strip()[:200] if isinstance(q, str) and q.strip() else "Something went wrong. What should the arm do?"
    if isinstance(a.get("reason"), str):
        out["reason"] = a["reason"][:200]
    return out


def parse_request(d):
    """What the page sent -> {"id", "text", "action"}: action is None when the AI must choose (free text), else an already-validated action dict.
    Raises ContractError for anything that is not understood."""
    if not isinstance(d, dict):
        raise ContractError("the request must be a JSON object")
    rid = str(d.get("id") or "")[:64]
    for word in ("confirm", "cancel"):                                                          # answering a "Fetch key 2?" question
        if word in d and "action" not in d and "text" not in d:
            tok = d[word]
            if not isinstance(tok, str) or not 1 <= len(tok) <= 32:
                raise ContractError("%s needs the code from the question" % word)
            return {"id": rid, "text": "", "action": None, word: tok}
    if isinstance(d.get("command"), str) and "action" not in d and "text" not in d:        # LEGACY
        act = LEGACY.get(d["command"])
        if act is None:
            raise ContractError("unknown command %r" % d["command"][:40])
        if act in ("fetch_key", "return_key"):
            return {"id": rid, "text": "", "action": {"action": "ask", "question": "Which key: 1, 2 or 3?", "reason": "the page did not say which key"}}
        return {"id": rid, "text": "", "action": validate_action({"action": act})}
    if "action" in d:                                                                         # a button: fetch / return / home / stop, with a key where needed
        names = {"fetch": "fetch_key", "return": "return_key", "home": "go_home", "stop": "stop", "status": "status"}
        name = names.get(d["action"], d["action"])
        return {"id": rid, "text": "", "action": validate_action(dict(d, action=name))}
    text = d.get("text")
    if not isinstance(text, str) or not text.strip():
        raise ContractError("the request needs text or an action")
    if len(text) > MAX_TEXT:
        raise ContractError("the request is longer than %d characters" % MAX_TEXT)
    return {"id": rid, "text": text.strip(), "action": None}


REPLY_KINDS = ("started", "confirm", "answer", "question", "stopped", "error")


def reply(rid, kind, message, action=None, job=None, by=None, token=None, error=None, heard=""):
    """The immediate answer to ONE request (job progress comes separately as job_status packets). PLACEHOLDER shape, like the rest.
    started  a job began (job = its id)           confirm   say yes/no to this action first (token = the code to send back)
    answer   information, nothing moved           question  the AI needs one more detail from the person
    stopped  the arm was told to hold             error     refused: error = {"code","title","detail","hint"}
    heard: the words as understood; action: what was decided; by: "button" | "keywords" | "groq" | "rules"."""
    if kind not in REPLY_KINDS:
        raise ValueError("kind must be one of %s" % (REPLY_KINDS,))
    return {"v": VERSION, "id": rid, "kind": kind, "message": message, "action": action, "job": job, "by": by, "token": token, "error": error, "heard": heard}


PLAIN_BY_CODE = {
    "EXE_MISSING": "The arm's control program could not be found, so nothing was sent. Ask the technician to check the installation.",
    "NOT_REACHED": "The arm did not answer in time. Check the USB cable and that the arm is powered, then try again.",
    "EXE_FAILED": "The arm's control program stopped with an error, so the move was cancelled.",
    "STOPPED": "The arm was stopped. It is holding where it was.",
    "NEEDS_PERSON": "The arm needs a person to look at it before it carries on.",
    "BUSY": "The arm is still busy with another job.",
    "NO_POSITION": "The arm's position is not known yet, so nothing was moved.",
}
# What the board's own error names (read out of Sam's exe message) mean at the desk.
PLAIN_BY_BOARD = (("Invalid Angle", "A move asked a joint to go past its range, so the arm refused it."),
                  ("Out Of Limits", "A move went outside what the arm can reach, so it was refused."),
                  ("Emergency Stop", "The emergency stop was pressed. Release it and check the arm before trying again."),
                  ("Motor Stall", "A joint could not move, so something may be in its way. Check the arm is clear."),
                  ("Over Current", "A motor drew too much power. Switch off, check nothing is blocking it, then try again."),
                  ("Overtemperature", "A motor is too hot. Leave the arm to cool before trying again."),
                  ("Power Failure", "The arm lost power. Check the supply."),
                  ("Servo", "The arm's servos did not start up. Switch the arm off and on again."),
                  ("Invalid Packet", "The arm received a garbled command, so it did nothing. Try again."),
                  ("Timed out", "The arm did not answer in time. Check the USB cable and that the arm is powered."),
                  ("connection lost", "The USB link to the arm was lost. Check the cable."),
                  ("Cannot open", "The arm's USB port could not be opened. Check the cable, and that no other program is using it."),
                  ("outside the reachable", "That position is out of the arm's reach, so nothing was moved."))


def explain(error):
    """A plain-English sentence for the person at the desk, from a job error ({"code","title","detail"}). Fixed text, so it can never be wrong
    about what to do: the board's own error names win over the generic one for the code."""
    if not isinstance(error, dict):
        return ""
    blob = "%s %s" % (error.get("title", ""), error.get("detail", ""))
    for needle, text in PLAIN_BY_BOARD:
        if needle.lower() in blob.lower():
            return text
    return PLAIN_BY_CODE.get(error.get("code"), "")


def job_status(job, status, step=None, of=None, message="", error=None):
    """The status packet going back to the page. error: None or {"code", "title", "detail"} (the same fields the hub's structured errors have)."""
    if status not in STATUSES:
        raise ValueError("status must be one of %s" % (STATUSES,))
    if error is not None and not (isinstance(error, dict) and {"code", "title"} <= set(error)):
        raise ValueError("error needs code and title")
    led = "attention" if error and error.get("code") == "NEEDS_PERSON" else LED[status]
    out = {"v": VERSION, "job": job, "status": status, "step": step, "of": of, "message": message, "error": error, "led": led}
    if error:
        out["plain"] = explain(error)
    return out


def step_message(job, step, of, pose):
    """The message to the low-level side (Sam's Python code) for ONE step of a job. PLACEHOLDER: Sam has not defined the JSON yet.
    pose: {"x", "y", "z", "angle" (degrees), optional "speed" (mm/s), optional "action": "grab" | "release"}. Units are mm and degrees."""
    for k in ("x", "y", "z", "angle"):
        _num(pose.get(k), k)
    magnet = {"grab": "on", "release": "off", None: None}.get(pose.get("action"), "bad")
    if magnet == "bad":
        raise ContractError("action must be grab or release")
    return {"v": VERSION, "job": job, "type": "move", "step": step, "of": of,
            "target": {"x": float(pose["x"]), "y": float(pose["y"]), "z": float(pose["z"]), "pitch": float(pose["angle"]), "speed": pose.get("speed")},
            "magnet": magnet}
