"""Checks around an AI-chosen task, kept apart from the hub so they can be tested without hardware.

The model only CHOOSES a taught sequence. Before anything moves, check() compares that choice with what the arm can actually see
(the state packet: where each key is, whether it is busy). After the run, verify() checks the key really ended up where the
sequence says it should. Every failure is a structured error: {"code", "title", "detail", "hint"} so the dashboards can show it.
"""
import re

SCOPE = ("This is a key-fetching desk: 3 numbered keys start in boxes 1 to 3, there is one tray, and the arm moves a key between "
         "a box and the tray with an electromagnet. It cannot do anything else.")
_TOPIC = re.compile(r"\b(keys?|box(es)?|tray|fetch|bring|return|put|take|move|pick|drop|give|hand)\b", re.I)


STOP_RE = re.compile(r"\b(stop|halt|abort|freeze|e-?stop|emergency|cancel)\b", re.I)
_TOPIC_WORDS = {"key", "keys", "box", "boxes", "tray"}


# ---- free movement: small relative nudges only (x right, y away from the base, z up). Never used for fetching or returning keys. ----
MOVE_MAX_MM = 100.0        # per command; ask again for more
_DIR = {"up": (0, 0, 1), "raise": (0, 0, 1), "lift": (0, 0, 1), "down": (0, 0, -1), "lower": (0, 0, -1), "left": (-1, 0, 0), "right": (1, 0, 0),
        "forward": (0, 1, 0), "forwards": (0, 1, 0), "back": (0, -1, 0), "backward": (0, -1, 0), "backwards": (0, -1, 0)}
_MOVE = re.compile(r"\b(up|down|raise|lift|lower|left|right|forwards?|backwards?|back)\b(?:\s+(?:by|about))?\s+(\d+(?:\.\d+)?)\s*(mm|millimet\w*|cm|centimet\w*)\b", re.I)


def has_topic(request):
    return bool(set(re.findall(r"[a-z]+", request.lower())) & _TOPIC_WORDS)


def parse_move(request):
    """'move up 2 cm and left 5 mm' -> {"dx","dy","dz"} in mm. Only with an explicit number and unit, and never in a request about keys, boxes or the tray."""
    if has_topic(request):
        return None
    d = [0.0, 0.0, 0.0]
    found = False
    for m in _MOVE.finditer(request):
        mm = float(m.group(2)) * (10.0 if m.group(3).lower().startswith("c") else 1.0)
        for i, c in enumerate(_DIR[m.group(1).lower()]):
            d[i] += c * mm
        found = True
    return {"dx": d[0], "dy": d[1], "dz": d[2]} if found else None


UNDO_WORDS = {"undo", "back", "reverse", "revert", "restore", "opposite", "return"}


def undo_move(request, last_move):
    """'move it back' / 'undo' right after a nudge -> the opposite nudge, else None. Only when the last thing done was a nudge,
    and never for a request about keys, boxes or the tray, or one that names a distance (that is a new move) or home."""
    if not last_move or has_topic(request) or parse_move(request):
        return None
    w = set(re.findall(r"[a-z]+", request.lower()))
    if not w & UNDO_WORDS or w & {"home", "default", "rest", "magnet"}:
        return None
    try:
        return {"action": "move_by", "reason": "undoing the last nudge", **{k: -float(last_move[k]) for k in ("dx", "dy", "dz")}}
    except (TypeError, ValueError, KeyError):
        return None




def is_stop(request):
    """Stopping is safe even when the guess is wrong, so it is decided here, before any AI or network call."""
    return bool(STOP_RE.search(request))


def keyword_action(request, last_move=None):
    """A plan for the quick commands (stop, home, magnet, status) found by words alone, or None. Used without Groq and as a double check."""
    w = set(re.findall(r"[a-z]+", request.lower()))
    if is_stop(request):
        return {"action": "stop", "reason": "stop word"}
    on, off = w & {"on", "enable", "activate", "engage", "grab"}, w & {"off", "disable", "deactivate", "release", "drop"}
    if ("magnet" in w or w & {"release", "drop"}) and bool(on) != bool(off):
        return {"action": "magnet", "on": bool(on), "reason": "magnet words"}
    mv = parse_move(request)
    if mv:
        return dict({"action": "move_by", "reason": "explicit distance"}, **mv)
    undo = undo_move(request, last_move)
    if undo:
        return undo
    if w & {"home", "default", "rest"} and not w & _TOPIC_WORDS:
        return {"action": "go_home", "reason": "home words"}
    if (w & {"status", "where", "holding", "state"} or request.strip().endswith("?")) and not w & {"put", "move", "take", "bring", "fetch", "give", "return"}:
        return {"action": "status", "reason": "question"}
    return None


















