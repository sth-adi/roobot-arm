"""Training mode: the controller's sticks move a virtual arm, and "Save here" on the user page stores wherever that arm is.
The real arm never moves. server.py runs this beside the front door when it is started with --ai train.

It follows the latest packet the server received (sim/armsim.py is the model of Sam's firmware), writes the arm's tip into the
front door's VirtualArm so /arm/teach where reads it, and does the reverse after a job (the arm jumps to where the job left it)."""
import os
import sys
import threading
import time

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from sim.armsim import ArmSim, STALE_S, inverse_kin  # noqa: E402


class Trainer:
    def __init__(self, arm, busy, get_packet, hz=50):
        """arm: the VirtualArm (get_pose / set_pose). busy(): True while a job runs (the controller is ignored then).
        get_packet(): (wire dict or None, seconds since it arrived)."""
        self.arm, self.busy, self.get_packet, self.dt = arm, busy, get_packet, 1.0 / hz
        self.sim = ArmSim()
        self.last = None                                    # the pose we last wrote to the arm
        self.stop = threading.Event()
        self.set_arm()

    def set_arm(self):
        x, y, z, a = self.sim.pose()
        self.last = {"x": round(x, 1), "y": round(y, 1), "z": round(z, 1), "angle": round(a, 1)}
        self.arm.set_pose(self.last)

    def follow_job(self):
        """A job (or Recover) moved the arm: put the model at that pose, if it is reachable."""
        pose = self.arm.get_pose()
        if pose != self.last:
            g = inverse_kin((pose["x"], pose["y"], pose["z"], pose["angle"]), self.sim.angles, self.sim.limits, self.sim.tool)
            if g is not None:
                self.sim.angles = tuple(g)
            self.last = pose

    def tick(self, dt):
        if self.busy():
            return
        self.follow_job()
        wire, age = self.get_packet()
        if wire is not None and age < STALE_S:
            wire = dict(wire, Y=False)                      # Y starts a replay on the old dashboard; not used here
        else:
            wire = None
        self.sim.step(wire, dt)
        x, y, z, a = self.sim.pose()
        new = {"x": round(x, 1), "y": round(y, 1), "z": round(z, 1), "angle": round(a, 1)}
        if new != self.last:
            self.last = new
            self.arm.set_pose(new)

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
