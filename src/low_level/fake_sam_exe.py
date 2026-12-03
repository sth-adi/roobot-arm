"""A stand-in for Sam's exe, for testing everything else while we do not have the real one.

    echo '<json> 115200 COM5' | python src/low_level/fake_sam_exe.py [--speedup N] [--fail-port NAME]

It behaves the way Sam's V2 source does (see ExeSender in src/low_level/lowlevel.py): the JSON, the baud rate and the port come on STANDARD INPUT, in that order. It reads his start-point/end-point JSON (or his angle-list form),
checks it, "plans" the straight line with our own planner (so an unreachable point fails, as his IK would), waits as long as the move would take, prints
what it did and exits 0. A bad instruction exits 2 and says why. It touches no hardware: the COM port is only echoed.
"""
import argparse
import json
import math
import os
import sys
import time

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "high_level_logic"))
import planner  # noqa: E402


def fail(msg):
    print("ERROR: " + msg)
    sys.exit(2)


def read_input():
    """Standard input as Sam's main() reads it: one JSON value, then the baud rate, then the port name."""
    text = sys.stdin.read()
    try:
        msg, end = json.JSONDecoder().raw_decode(text.lstrip())
    except ValueError as e:
        fail("Invalid JSON: %s" % e)
    rest = text.lstrip()[end:].split()
    if len(rest) < 2 or not rest[0].isdigit():
        fail("Failed to read the baud rate or serial port")
    return msg, int(rest[0]), rest[1]


def point(d, name):
    p = d.get(name)
    try:
        return (float(p["x"]), float(p["y"]), float(p["z"]), math.radians(float(p["toolDegrees"])))
    except (TypeError, KeyError, ValueError):
        fail("%s needs numeric x, y, z and toolDegrees" % name)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--speedup", type=float, default=1.0, help="wait this many times shorter than the real move would take")
    ap.add_argument("--fail-port", help="act as if this port cannot be opened")
    a = ap.parse_args()
    msg, a.baud, a.port = read_input()
    if a.fail_port and a.port == a.fail_port:
        print("ERROR: could not open %s" % a.port)
        sys.exit(3)
    if isinstance(msg, list):                                     # his first form: a timed list of joint angles
        try:
            rows = [(float(r["Millis"]), [float(r["S%d" % j]) for j in (1, 2, 3, 4)]) for r in msg]
        except (TypeError, KeyError, ValueError):
            fail("each angle row needs Millis, S1, S2, S3 and S4")
        if not rows or any(not 0 <= v <= 180 for _, q in rows for v in q):
            fail("the angle list is empty or has an angle outside 0-180")
        duration = max(t for t, _ in rows) / 1000.0
        what = "%d angle rows" % len(rows)
    elif isinstance(msg, dict):                                   # his second form: start point and end point
        start, end = point(msg, "StartPoint"), point(msg, "EndPoint")
        try:
            speed = float(msg["speed"])
            if not speed > 0:
                raise ValueError
        except (TypeError, KeyError, ValueError):
            fail("speed must be a positive number")
        try:
            plan = planner.plan(start, end, speed_mm_s=speed)
        except planner.PlanError as e:
            fail("%s: %s" % (e.title, e.detail))
        lim = msg.get("AngleLimits")
        if lim is not None:                                       # his code treats any AngleLimits it is given as hard limits: 0/0 rejects every move
            try:
                if any(lim[j]["Min"] > lim[j]["Max"] for j in ("S1", "S2", "S3", "S4")):
                    fail("Joint limits must be finite and minimum cannot exceed maximum")
                if all(lim[j]["Min"] == lim[j]["Max"] == 0 for j in ("S1", "S2", "S3", "S4")):
                    fail("S1 angle is outside configured limits [0, 0] degrees (AngleLimits of all 0/0 reject every move: leave AngleLimits out instead)")
            except (TypeError, KeyError):
                fail("AngleLimits must contain Min and Max for S1, S2, S3 and S4")
        tool = msg.get("Tool", 0)
        if tool not in (0, 1, True, False):
            fail("Tool must be 0 or 1")
        duration = plan["duration"]
        what = "line %s -> %s at %g mm/s (%d samples), magnet %s" % (tuple(round(v, 1) for v in start[:3]), tuple(round(v, 1) for v in end[:3]), speed, plan["steps"], "ON" if tool else "off")
    else:
        fail("the instructions must be a list of angles or an object with StartPoint and EndPoint")
    print("fake exe: %s on %s at %d baud, about %.1f s" % (what, a.port, a.baud, duration))
    time.sleep(duration / max(a.speedup, 1e-6))
    print("done")


if __name__ == "__main__":
    main()
