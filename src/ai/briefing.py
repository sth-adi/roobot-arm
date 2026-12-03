"""What the AI is told about the desk, the keys and the rules, and what it may decide with that. ONE place, so the team can edit it and the report can quote it.

The AI reads this on every request (assistant.py) and may use it for two real decisions: which key a request means, and how carefully to handle it
(care: "normal" or "gentle"; gentle slows the whole route, see routes.CARE_FACTOR). Every choice must name the rule that drove it. Code then checks the
choice: an unknown rule is dropped, and a rule that CODE enforces (a fragile key is always gentle) overrides the AI. The AI never sees a coordinate,
the directory it reads (car, colour, registration, customer) may include names: the team has decided that is acceptable.

PLACEHOLDER content: the key types are demo values and the standards are a reference list for the team to confirm (see the AI Subsystem Guide, R-0.1)."""
VERSION = "0.1"

DESK = ("An unmanned car hire desk. The customer waits at the tray. The arm fetches a key from one of three numbered boxes to the tray, "
        "and returns keys from the tray to their boxes. It never touches anything else.")

KEY_TYPES = {                                            # per key number; fragile keys are always handled gently (R2)
    "1": {"type": "plastic fob", "fragile": True},
    "2": {"type": "metal key", "fragile": False},
    "3": {"type": "plastic fob", "fragile": True},
}

RULES = {
    "R1": "If a customer is waiting at the tray, or the person is in a hurry near the arm, use gentle care (slower, so nobody is startled or hurt).",
    "R2": "Keys with a plastic fob are fragile: always gentle care. (Enforced by code.)",
    "R3": "Staff returning keys with no customer present may use normal care.",
    "R4": "If the person asks for careful, slow, gentle or fragile handling, use gentle care.",
    "R5": "Otherwise use normal care.",
}

STANDARDS = ("Reference only, for the team to confirm: UK Supply of Machinery (Safety) Regulations 2008; ISO 10218 (industrial robot safety). "
             "Principle adopted: the closer a person is, the slower the arm moves.")


def fragile(key):
    return bool(KEY_TYPES.get(str(key), {}).get("fragile"))


def text():
    """The briefing as the AI sees it."""
    keys = "; ".join("key %s: %s%s" % (k, v["type"], " (fragile)" if v["fragile"] else "") for k, v in sorted(KEY_TYPES.items()))
    rules = " ".join("%s: %s" % (k, v) for k, v in RULES.items())
    return "Desk: %s Key types: %s. Rules: %s Standards: %s" % (DESK, keys, rules, STANDARDS)
