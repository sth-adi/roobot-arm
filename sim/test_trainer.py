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
        t = T.Trainer(self.arm, lambda: self.busy, lambda: (self.wire, self.age))
        t.set_enabled(True)
        return t

    def run_for(self, t, seconds, dt=0.02):
        for _ in range(int(seconds / dt)):
            t.tick(dt)

    def test_starts_at_home_and_publishes_it(self):
        self.make(None)
        self.assertEqual(self.arm.get_pose(), T.HOME)

    def test_the_sticks_do_nothing_until_training_is_switched_on(self):
        t = self.make()
        t.set_enabled(False)
        self.run_for(t, 1.0)
        self.assertEqual(self.arm.get_pose(), T.HOME)
        t.set_enabled(True)
        self.run_for(t, 1.0)
        self.assertNotEqual(self.arm.get_pose(), T.HOME)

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


class RealArmTest(unittest.TestCase):
    """With an exe: the sticks set a target, a worker moves the real arm there in short moves, and the target never runs far ahead."""

    class Mover:
        def __init__(self, arm):
            self.arm, self.moves = arm, []

        def run(self, steps, job=""):
            self.moves.append(dict(steps[0]))
            self.arm.set_pose({k: steps[0][k] for k in ("x", "y", "z", "angle")})

    def make(self):
        self.arm = V.VirtualArm()
        self.mover = self.Mover(self.arm)
        self.errors = []
        self.busy, self.wire = False, UP
        t = T.Trainer(self.arm, lambda: self.busy, lambda: (self.wire, 0.0), mover=self.mover, on_error=self.errors.append)
        t.set_enabled(True)
        return t

    def test_target_stays_close_to_the_real_arm(self):
        t = self.make()
        for _ in range(200):                                   # 4 s of stick with no move done: the arm has not moved
            t.tick(0.02)
        self.assertEqual(self.arm.get_pose(), T.HOME)
        self.assertLessEqual(T._dist(t.pose, self.arm.get_pose()), T.MAX_LEAD_MM + 1)

    def test_the_worker_moves_the_real_arm_to_the_target(self):
        t = self.make()
        for _ in range(30):
            t.tick(0.02)
        self.assertTrue(t.drive())
        self.assertEqual(self.mover.moves[0]["y"], t.pose["y"])
        self.assertEqual(self.arm.get_pose()["y"], t.pose["y"])
        self.assertFalse(t.drive())                            # already there

    def test_nothing_moves_while_a_job_runs(self):
        t = self.make()
        for _ in range(30):
            t.tick(0.02)
        self.busy = True
        self.assertFalse(t.drive())

    def test_a_failed_move_is_reported_and_the_target_falls_back(self):
        t = self.make()
        for _ in range(30):
            t.tick(0.02)

        def boom(steps, job=""):
            raise RuntimeError("exe failed")
        self.mover.run = boom
        t.drive()
        self.assertEqual(len(self.errors), 1)
        self.assertEqual(t.pose, self.arm.get_pose())

    def test_after_a_job_the_sticks_carry_on_from_where_the_job_left_the_arm(self):
        t = self.make()
        self.busy = True
        t.tick(0.02)
        self.arm.set_pose({"x": 30.0, "y": 220.0, "z": 180.0, "angle": 0.0})
        self.busy, self.wire = False, None
        t.tick(0.02)
        self.assertEqual(t.pose, {"x": 30.0, "y": 220.0, "z": 180.0, "angle": 0.0})


if __name__ == "__main__":
    unittest.main()
