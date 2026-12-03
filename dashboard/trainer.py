"""Training mode: the controller's sticks move the arm, and "Save here" on the user page stores wherever the arm is.

The pose is dead-reckoned (the arm cannot report where it is) and every position is checked with the same planner the jobs use (Sam's inverse
kinematics and joint limits), so a spot you can reach here is one a job can plan to.
  * With no exe (python launch.py, practice): a virtual arm follows the sticks instantly. Nothing real moves.
  * With Sam's exe (python launch.py --exe ...): a worker sends the real arm, through the exe, to the latest stick target in short moves.
    The saved position is where the real arm last arrived, and the target never runs more than MAX_LEAD_MM ahead of it.
The page's Training switch turns it on and off (set_enabled): off, the sticks do nothing.
After a job, or when a stop leaves the position uncertain, the sticks carry on from where the arm is."""
import math
import threading
import time

try:
    import planner as PL
except ImportError:                                    # imported as dashboard.trainer
    from dashboard import planner as PL

HOME = {"x": 0.0, "y": 250.0, "z": 250.0, "angle": 0.0}
SPEED_MM_S = 20.0            # tip speed at full stick (the firmware's ChordSense)
ANGLE_DEG_S = 20.0           # tool angle speed at full stick
MOVE_MM_S = 40.0             # speed of the exe's catch-up moves on the real arm
MAX_LEAD_MM = 15.0           # the stick target stays this close to where the real arm is
MIN_MOVE_MM = 1.0
DEADZONE = 0.2
STALE_S = 0.5                # no packet newer than this = no motion (the controller sends many per second; if it dies the arm stops within half a second)


def _dz(v):
    v = float(v or 0)
    return 0.0 if abs(v) < DEADZONE else v


def reachable(p):
    """True if the planner can put the tool tip at p (inside the reach and Sam's joint limits)."""
    try:
        q = PL.inverse_kim(p["x"], p["y"], p["z"], math.radians(p["angle"]))
        PL._check_limits(q, PL._bounds(PL.DEFAULT_LIMITS), "")
        return True
    except PL.PlanError:
        return False


def _dist(a, b):
    return math.dist((a["x"], a["y"], a["z"]), (b["x"], b["y"], b["z"])) + abs(a["angle"] - b["angle"])


class Trainer:
    def __init__(self, arm, busy, get_packet, mover=None, on_error=None, hz=50):
        """arm: the VirtualArm (get_pose / set_pose); with a mover it is the arm's last known real pose. busy(): True while a job runs.
        get_packet(): (wire dict or None, seconds since it arrived). mover: an ExeSender, to move the real arm. on_error(BackendError)."""
        self.arm, self.busy, self.get_packet, self.mover, self.on_error, self.dt = arm, busy, get_packet, mover, on_error, 1.0 / hz
        self.pose = dict(HOME)                              # where the sticks want the arm
        self.was_busy = False
        self.enabled = False                                # off until the user page's Training switch is on
        self.stop = threading.Event()
        if not mover:
            self.arm.set_pose(self.pose)

    def set_enabled(self, on):
        self.enabled = bool(on)
        self.pose = self.arm.get_pose()                     # start from where the arm is; nothing jumps

    def tick(self, dt):
        if not self.enabled:
            return
        busy = self.busy()
        if busy:
            self.was_busy = True
            return
        if self.mover:
            if self.was_busy:                               # a job ended: carry on from where it left the arm
                self.pose = self.arm.get_pose()
        elif self.arm.get_pose() != self.pose:
            self.pose = self.arm.get_pose()
        self.was_busy = False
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
        if want == self.pose or not reachable(want):
            return
        if self.mover and not wire.get("B") and _dist(want, self.arm.get_pose()) > MAX_LEAD_MM:
            return                                          # the real arm is still catching up
        self.pose = want
        if not self.mover:
            self.arm.set_pose(want)

    def drive(self):
        """Real arm only: one exe move at a time to the latest target."""
        if not self.enabled or self.busy() or _dist(self.pose, self.arm.get_pose()) < MIN_MOVE_MM:
            return False
        step = dict(self.pose, speed=MOVE_MM_S, label="training move")
        try:
            self.mover.run([step], "training")
        except Exception as e:                              # a failed or stopped move: nobody knows where the arm is now
            if self.on_error:
                self.on_error(e)
            self.pose = self.arm.get_pose()
        return True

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

    def run_drive(self):
        while not self.stop.is_set():
            try:
                if not self.drive():
                    time.sleep(0.05)
            except Exception as e:
                print("trainer drive error:", e)
                time.sleep(0.5)

    def start(self):
        threading.Thread(target=self.run, daemon=True).start()
        if self.mover:
            threading.Thread(target=self.run_drive, daemon=True).start()
