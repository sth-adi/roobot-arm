"""Training mode: sticks move the virtual arm, teach-where reads it, a job's end pose is followed, and a running job ignores the controller."""
import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "dashboard"))
from dashboard import trainer as T, virtual as V  # noqa: E402

UP = {"LSX": 0.0, "LSY": -1.0, "RSX": 0.0, "RSY": 0.0, "A": False, "B": False, "X": False, "Y": False}


class TrainerTest(unittest.TestCase):
    def make(self, wire=UP, age=0.0, busy=False):
        self.arm = V.VirtualArm()
        self.busy, self.wire, self.age = busy, wire, age
        return T.Trainer(self.arm, lambda: self.busy, lambda: (self.wire, self.age))

    def run_for(self, t, seconds, dt=0.02):
        for _ in range(int(seconds / dt)):
            t.tick(dt)

    def test_starts_at_home_and_publishes_it(self):
        self.make(None)
        self.assertEqual(self.arm.get_pose(), T.HOME)

    def test_sticks_move_the_arm(self):
        t = self.make()
        y0 = self.arm.get_pose()["y"]
        self.run_for(t, 2.0)
        self.assertLess(self.arm.get_pose()["y"], y0 - 20)

    def test_never_leaves_a_pose_the_planner_refuses(self):
        t = self.make()
        self.run_for(t, 30.0)                                  # push far past the reach
        self.assertTrue(T.reachable(self.arm.get_pose()))

    def test_b_goes_home(self):
        t = self.make()
        self.run_for(t, 1.0)
        self.wire = dict(UP, B=True)
        t.tick(0.02)
        self.assertEqual(self.arm.get_pose(), T.HOME)

    def test_no_packet_or_a_stale_one_means_no_motion(self):
        t = self.make(None)
        self.run_for(t, 1.0)
        self.assertEqual(self.arm.get_pose(), T.HOME)
        t = self.make(UP, age=60.0)
        self.run_for(t, 1.0)
        self.assertEqual(self.arm.get_pose(), T.HOME)

    def test_controller_is_ignored_while_a_job_runs(self):
        t = self.make(busy=True)
        before = self.arm.get_pose()
        self.run_for(t, 1.0)
        self.assertEqual(self.arm.get_pose(), before)

    def test_follows_where_a_job_left_the_arm(self):
        t = self.make(None)
        self.arm.set_pose({"x": 50.0, "y": 200.0, "z": 150.0, "angle": 0.0})
        t.tick(0.02)
        p = self.arm.get_pose()
        self.assertEqual(p, {"x": 50.0, "y": 200.0, "z": 150.0, "angle": 0.0})


if __name__ == "__main__":
    unittest.main()
