"""Training mode: the controller's sticks move a virtual arm, and "Save here" on the user page stores wherever that arm is.
The real arm never moves. server.py runs this beside the front door when it is started with --ai train.

Every position is checked with the same planner the jobs use (Sam's inverse kinematics and joint limits), so a spot you can reach here
is one a job can plan to. The arm follows the latest packet the server received; after a job it carries on from where the job left it."""
import threading
import time

try:
    import planner as PL
except ImportError:                                    # imported as dashboard.trainer
    from dashboard import planner as PL

HOME = {"x": 0.0, "y": 250.0, "z": 250.0, "angle": 0.0}
SPEED_MM_S = 20.0            # tip speed at full stick (the firmware's ChordSense)
ANGLE_DEG_S = 20.0           # tool angle speed at full stick
DEADZONE = 0.2
STALE_S = 1.5                # no packet newer than this = no motion


def _dz(v):
    v = float(v or 0)
    return 0.0 if abs(v) < DEADZONE else v


def reachable(p):
    """True if the planner can put the tool tip at p (inside the reach and Sam's joint limits)."""
    try:
        q = PL.inverse_kim(p["x"], p["y"], p["z"], p["angle"] * 3.141592653589793 / 180.0)
        PL._check_limits(q, PL._bounds(PL.DEFAULT_LIMITS), "")
        return True
    except PL.PlanError:
        return False


class Trainer:
    def __init__(self, arm, busy, get_packet, hz=50):
        """arm: the VirtualArm (get_pose / set_pose). busy(): True while a job runs (the controller is ignored then).
        get_packet(): (wire dict or None, seconds since it arrived)."""
        self.arm, self.busy, self.get_packet, self.dt = arm, busy, get_packet, 1.0 / hz
        self.pose = dict(HOME)
        self.stop = threading.Event()
        self.arm.set_pose(self.pose)

    def tick(self, dt):
        if self.busy():
            return
        if self.arm.get_pose() != self.pose:               # a job (or Recover) moved the arm: carry on from there
            self.pose = self.arm.get_pose()
        wire, age = self.get_packet()
        if wire is None or age >= STALE_S:
            return
        if wire.get("B"):
            want = dict(HOME)
        else:
            dt = min(dt, 0.1)
            want = {"x": self.pose["x"] + _dz(wire.get("LSX")) * SPEED_MM_S * dt,
                    "y": self.pose["y"] + _dz(wire.get("LSY")) * SPEED_MM_S * dt,
                    "z": self.pose["z"] + _dz(wire.get("RSY")) * SPEED_MM_S * dt,
                    "angle": self.pose["angle"] + _dz(wire.get("RSX")) * ANGLE_DEG_S * dt}
            want = {k: round(v, 1) for k, v in want.items()}
        if want != self.pose and reachable(want):
            self.pose = want
            self.arm.set_pose(want)

    def run(self):
        t = time.monotonic()
        while not self.stop.is_set():
            time.sleep(self.dt)
            now = time.monotonic()
            try:
                self.tick(now - t)
            except Exception as e:                          # never let the training loop die
                print("trainer error:", e)
            t = now

    def start(self):
        threading.Thread(target=self.run, daemon=True).start()
