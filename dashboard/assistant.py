"""The AI step of the coordinate design: a plain-language request -> ONE action from contract.MENU, or a question back to the person.

The model only CHOOSES from the menu. It never sees a coordinate and never writes an angle, a path or a packet; whatever it answers is checked by
contract.validate_action, and an answer that does not fit is refused (the keyword matcher then decides, and the reason is reported).
Stop is decided here by words, before any network call. With no GROQ_API_KEY, no network or a refused answer, keywords do the choosing.
Code after this point (the route generator, the planner checks, the hub) turns the action into movement.
"""
import json
import re
import time
import urllib.request

try:
    import agent as AG
    import briefing as BR
    import contract as C
    from preflight import is_stop, keyword_action, has_topic
except ImportError:                                    # imported as dashboard.assistant
    from dashboard import agent as AG, briefing as BR, contract as C
    from dashboard.preflight import is_stop, keyword_action, has_topic

WORD_KEYS = {"one": 1, "first": 1, "two": 2, "second": 2, "three": 3, "third": 3}
FETCH = {"fetch", "get", "bring", "give", "collect", "grab", "pick", "take", "need", "want", "hand", "request"}
RETURN = {"return", "put", "replace", "store", "restore", "back", "returning"}


def _key_in(request):
    found = set()
    for w in re.findall(r"[a-z0-9]+", request.lower()):
        if w in ("1", "2", "3"):
            found.add(int(w))
        elif w in WORD_KEYS:
            found.add(WORD_KEYS[w])
    return found.pop() if len(found) == 1 else None


FILLER = {"the", "a", "an", "for", "of", "to", "my", "mr", "mrs", "ms", "miss", "dr", "please", "car", "key", "keys", "and", "is", "its", "s", "with", "from", "in", "on"}


def find_key(request, directory):
    """The one key whose label (car, colour, registration, customer) the request names, else None. Words only: it returns a key number
    1-3 and nothing else, so a wrong or odd match can at worst pick the wrong key (which is confirmed first), never a position."""
    if not directory:
        return None
    req = {w for w in re.findall(r"[a-z0-9]+", request.lower()) if w not in FILLER and len(w) > 1}
    scores = {}
    for k, entry in directory.items():
        words = set()
        for f in ("car", "colour", "reg", "customer"):
            text = str(entry.get(f, "")).lower()
            words |= {w for w in re.findall(r"[a-z0-9]+", text) if w not in FILLER and len(w) > 1}
            if f == "reg" and text:
                words.add(re.sub(r"[^a-z0-9]", "", text))                                   # "AB12CDE" typed without the space
        req_joined = {re.sub(r"[^a-z0-9]", "", request.lower())} if len(req) <= 6 else set()
        scores[k] = len(req & words) + (2 if any(r and r in j for j in req_joined for r in words if len(r) >= 6) else 0)
    top = max(scores.values(), default=0)
    winners = [k for k, v in scores.items() if v == top]
    return int(winners[0]) if top > 0 and len(winners) == 1 else None


def _personal_words(directory):
    """{key: words} that identify a person (customer name, registration) and must never reach the AI service."""
    out = {}
    for k, e in (directory or {}).items():
        ws = {w for w in re.findall(r"[a-z0-9]+", str(e.get("customer", "")).lower()) if w not in FILLER and len(w) > 1}
        reg = str(e.get("reg", "")).lower()
        ws |= {w for w in re.findall(r"[a-z0-9]+", reg) if len(w) > 1}
        if reg:
            ws.add(re.sub(r"[^a-z0-9]", "", reg))
        out[k] = ws
    return out


def scrub_request(request, directory):
    """(text safe to send to the AI, key). A customer name or registration in the request is matched HERE, on the laptop: the words are removed
    and, when they identify one key, "(key N)" is added so the AI still knows which key is meant. Requirement AI-08: no personal data to the AI service."""
    pw = _personal_words(directory)
    allwords = set().union(*pw.values()) if pw else set()
    hit_keys = set()
    def drop(m):
        w = m.group(0).lower()
        for k, ws in pw.items():
            if w in ws:
                hit_keys.add(k)
        return "the customer" if w in allwords else m.group(0)
    text = re.sub(r"[A-Za-z0-9]+", drop, request)
    joined = re.sub(r"[^a-z0-9]", "", request.lower())
    for k, ws in pw.items():                                           # a registration typed with other spacing, e.g. "ab12cde"
        if any(len(w) >= 6 and w in joined for w in ws):
            hit_keys.add(k)
            text = re.sub(r"(?i)\b" + r"\W*".join(re.escape(ch) for ch in next(w for w in ws if len(w) >= 6)) + r"\b", "the customer", text)
    text = re.sub(r"(the customer\W*)+", "the customer ", text).strip()
    key = int(next(iter(hit_keys))) if len(hit_keys) == 1 else None
    if key:
        text += " (key %d)" % key
    return text, key


def _care_words(request):
    return bool(set(re.findall(r"[a-z]+", request.lower())) & {"careful", "carefully", "gentle", "gently", "slow", "slowly", "fragile", "delicate"})


def apply_briefing(a, request=""):
    """Code's say over the AI's handling choice. A fragile key is ALWAYS gentle (rule R2, enforced here); an unknown rule id is dropped; the person's own
    careful/slow words (R4) are honoured even when the AI missed them. Returns the action with "overrides": [what code changed] (empty when nothing)."""
    a = dict(a)
    notes = []
    if a.get("action") == "plan":
        steps = []
        for st in a.get("steps", []):
            st = apply_briefing(st, request)
            notes += st.pop("overrides", [])
            steps.append(st)
        a["steps"] = steps
    elif a.get("action") in ("fetch_key", "return_key"):
        if a.get("rule") and a["rule"] not in BR.RULES:
            notes.append("dropped unknown rule %s" % a.pop("rule"))
        if BR.fragile(a.get("key")) and a.get("care") != "gentle":
            notes.append("key %s is fragile: gentle enforced (R2)" % a.get("key"))
            a["care"], a["rule"] = "gentle", "R2"
        elif _care_words(request) and a.get("care") != "gentle":
            notes.append("the request asked for careful handling: gentle (R4)")
            a["care"], a["rule"] = "gentle", "R4"
        if a.get("care") == "gentle" and not a.get("rule"):
            a["rule"] = "R1"
            notes.append("no rule named: R1 assumed")
    if notes:
        a["overrides"] = notes
    return a


SPLIT = re.compile(r"\s*(?:,|;|\band then\b|\bthen\b|\bafter that\b|\bafterwards\b|\band\b|\balso\b)\s*", re.I)


def split_request(request, directory=None):
    """A request of several parts ("fetch 1 and 3, then put 2 back") as a list of fetch / return / home actions, or None when it is one thing.
    A part with a key but no verb ("... and 3") takes the verb before it. Every part must be understood, else the whole request is NOT split:
    guessing half of a multi-part request is worse than asking."""
    pieces = [p for p in SPLIT.split(request) if p and p.strip()]
    if len(pieces) < 2:
        return None
    steps, verb = [], None
    for piece in pieces:
        w = set(re.findall(r"[a-z]+", piece.lower()))
        named = _key_in(piece) or find_key(piece, directory)
        if w & RETURN and not w & FETCH:
            verb = "return_key"
        elif w & FETCH and not w & RETURN:
            verb = "fetch_key"
        elif w & {"home"} and not named:
            steps.append({"action": "go_home"})
            continue
        elif not named:
            return None
        if verb is None or not named:
            return None
        steps.append({"action": verb, "key": named})
    steps = [st for st in steps]
    if len(steps) < 2 or len(steps) > C.PLAN_MAX_STEPS:
        return None
    try:
        return C.validate_action({"action": "plan", "steps": steps})
    except C.ContractError:
        return None


def keyword_decide(request, last_move=None, directory=None):
    """The decision by words alone. Always returns a valid action (ask when it is not sure)."""
    multi = split_request(request, directory)
    if multi:
        return dict(multi, by="keywords", reason="several steps")
    quick = keyword_action(request, last_move)
    if quick:
        a = {"action": {"home": "go_home"}.get(quick["action"], quick["action"]), **{k: v for k, v in quick.items() if k != "action"}}
        if a["action"] in C.MENU:
            try:
                return dict(C.validate_action(a), by="keywords")
            except C.ContractError:
                pass
    w = set(re.findall(r"[a-z]+", request.lower()))
    wants_return, wants_fetch = bool(w & RETURN), bool(w & FETCH)
    named = _key_in(request) or find_key(request, directory)
    if named and not wants_return and not wants_fetch:                  # "Smith's Golf": naming a car is asking for its key
        wants_fetch = True
    if wants_return != wants_fetch:
        a = {"action": "return_key" if wants_return else "fetch_key", "key": named, "reason": "keyword match"}
        try:
            return dict(C.validate_action(a), by="keywords")
        except C.ContractError:
            return {"action": "ask", "question": "Which key: 1, 2 or 3?", "reason": "no single key named", "by": "keywords"}
    if has_topic(request):
        return {"action": "ask", "question": "Do you want to fetch a key or return one, and which: 1, 2 or 3?", "reason": "unclear", "by": "keywords"}
    return {"action": "ask", "question": "I can fetch or return a key (1, 2 or 3), go home, or stop. Which would you like?", "reason": "off topic", "by": "keywords"}


def _call(system, user, key, model, timeout=15):
    extra = {"reasoning_effort": "low", "max_completion_tokens": 600} if "gpt-oss" in model else {"max_tokens": 200}
    body = json.dumps({**extra, "model": model, "temperature": 0, "response_format": {"type": "json_object"},
                       "messages": [{"role": "system", "content": system}, {"role": "user", "content": user[:C.MAX_TEXT]}]}).encode()
    req = urllib.request.Request(AG.GROQ_URL, body, {"Content-Type": "application/json", "Authorization": "Bearer " + key,
                                                   "User-Agent": "roobot-arm/1.0", "Accept": "application/json"})
    t0 = time.time()
    with urllib.request.urlopen(req, timeout=timeout) as r:
        out = json.loads(r.read())
    raw = out["choices"][0]["message"]["content"]
    return json.loads(raw), {"model": model, "ms": int((time.time() - t0) * 1000), "raw": raw[:500]}


def _choose(system, user, validate, timeout=15):
    """Ask Groq (model fallbacks as agent.py has them) and validate the answer. Returns (clean answer + meta, "") or (None, why it was not used)."""
    key = AG.api_key()
    if not key:
        return None, "no GROQ_API_KEY found (environment or .env in the repository folder)"
    err = ""
    try:
        import urllib.error
        order = list(dict.fromkeys([m for m in [AG._good_model[0], AG.GROQ_MODEL] + AG.FALLBACK_MODELS if m]))
        for m in order:
            try:
                ans, meta = _call(system, user, key, m, timeout)
            except urllib.error.HTTPError as e:
                err = AG._why(e)
                if e.code in (400, 403, 404):
                    continue
                break
            AG._good_model[0] = m
            try:
                return dict(validate(ans), by="groq", **meta), ""
            except C.ContractError as e:
                return None, "Groq's answer was refused: %s" % e
    except Exception as e:
        err = AG._why(e)
    return None, err


RECOVERY_RULES = ("You help a key-fetching robot arm recover from a failed step. You only CHOOSE one recovery action; you never write coordinates, angles or paths. "
                  'Answer ONLY with JSON: {"action": <"retry_step" | "lift_to_safe_height" | "go_home" | "release_magnet" | "ask_person" | "stop">, "question": <for ask_person>, "reason": <short>}. '
                  "retry_step runs the failed step again (the report says how many retries are left). lift_to_safe_height moves straight up, clear of every box. "
                  "go_home lifts, crosses and returns to the home position. release_magnet is only for when the key is held over the tray or its own box. "
                  "ask_person gives the person a question; stop leaves the arm where it is. Prefer retry_step for a timeout or a brief stall when retries are left; "
                  "prefer lift_to_safe_height when the arm is holding a key; never guess when a real fault is reported: ask_person.")


def recover(report):
    """report: the failure report jobs.py builds (error, step, of, label, holding, retries_left, pose_known, over). Returns a valid recovery action
    ({"action", ["question"], "by": "groq" | "rules", ["ai_error"]}). jobs.py has the final say: it checks that the action is allowed right now."""
    system = RECOVERY_RULES + " Failure report: " + json.dumps(report)
    a, err = _choose(system, "What should the arm do now?", C.validate_recovery, timeout=8)
    if a:
        return a
    return dict(rule_recovery(report), by="rules", ai_error=err)


def rule_recovery(report):
    """The fixed rule table used when the AI is not available: retry while retries are left, otherwise get clear and stop."""
    if report.get("retries_left", 0) > 0:
        return {"action": "retry_step", "reason": "retries left"}
    if report.get("holding") and report.get("pose_known"):
        return {"action": "lift_to_safe_height", "reason": "holding a key: get clear first"}
    if report.get("pose_known"):
        return {"action": "go_home", "reason": "no retries left"}
    return {"action": "ask_person", "question": "The arm stopped (%s). What should it do?" % report.get("error", {}).get("title", "a fault"), "reason": "position unknown"}


def _groq(request, state, key, model, timeout=15):
    system = ("You decide what a key-fetching robot arm should do. " + AG.SCOPE + " You only choose; you never write coordinates, angles or paths. "
              'Answer ONLY with JSON: {"action": <"fetch_key" | "return_key" | "go_home" | "stop" | "magnet" | "status" | "move_by" | "ask">, '
              '"key": <1, 2 or 3 for fetch_key/return_key>, "care": <"normal" | "gentle", for fetch_key/return_key>, "rule": <the rule id (R1-R5) that decided care>, "on": <true/false for magnet>, "dx": <mm>, "dy": <mm>, "dz": <mm>, "question": <for ask>, "reason": <short>}. '
              "If the person clearly asks for TWO OR MORE things in one request, answer {\"action\": \"plan\", \"steps\": [<2 to 4 steps, each {\"action\": \"fetch_key\"|\"return_key\"|\"go_home\", \"key\": 1-3}>]} "
              "in the order they were asked; a plan is never used for one thing. "
              "fetch_key moves a key from its box to the tray; return_key moves it from the tray back to its box. If the person did not say which key, or the request is unclear, "
              "use ask with one short question. move_by is a small nudge (at most 100 mm total) and is NEVER used to fetch or return a key. status is a question, no motion. "
              "Briefing: " + BR.text() + " For fetch_key and return_key always choose care and name the rule that decided it. "
              "Key directory (which car and colour each key number belongs to; use it to turn a description into the key number. A customer is written as (key N) in the request): "
              + json.dumps({k: {f: e.get(f, "") for f in ("car", "colour")} for k, e in (state.get("directory") or {}).items()}) + ". "
              "Arm state: " + json.dumps({k: state.get(k) for k in ("busy", "at_home", "holding", "keys")}))
    return _call(system, request, key, model, timeout)


def decide(request, state=None):
    """{"action": ..., fields, "by": "keywords" | "groq", ["ai_error": why Groq was not used]}; the action is always inside the contract."""
    state = state or {}
    if is_stop(request):                                         # safe even when it is a wrong guess, and needs no network
        return {"action": "stop", "reason": "stop word", "by": "keywords"}
    key = AG.api_key()
    err = ""
    sent, _ = scrub_request(request, state.get("directory"))             # what the AI service is allowed to see (AI-08)
    if key:
        try:
            import urllib.error
            order = list(dict.fromkeys([m for m in [AG._good_model[0], AG.GROQ_MODEL] + AG.FALLBACK_MODELS if m]))
            for m in order:
                try:
                    ans, meta = _groq(sent, state, key, m)
                except urllib.error.HTTPError as e:
                    err = AG._why(e)
                    if e.code in (400, 403, 404):
                        continue
                    break
                AG._good_model[0] = m
                try:
                    a = C.validate_action(ans)
                except C.ContractError as e:
                    err = "Groq's answer was refused: %s" % e
                    break
                return dict(apply_briefing(a, request), by="groq", sent=sent, briefing=BR.VERSION, **meta)
        except Exception as e:
            err = AG._why(e)
    else:
        err = "no GROQ_API_KEY found (environment or .env in the repository folder)"
    d = apply_briefing(keyword_decide(request, state.get("last_move"), state.get("directory")), request)
    d["ai_error"] = err
    return d
