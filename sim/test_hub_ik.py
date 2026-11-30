"""The hub side of "the board runs the inverse kinematics": reading the real arm's calibration from the end server (read-only), giving it to the
virtual arm, the local server and the board, and choosing between pose frames and joint-angle frames. No board and no network are needed."""
import os
import sys
import threading
import time
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "dashboard"))
import serial_link  # noqa: E402

REAL = {"jointLimits": [[11, 180], [0, 115], [161, 21], [0, 180]], "joint0s": [95, 115, 27, 127]}      # what the end server returned (old key name for the homes)
REAL_PAIR = ([[11, 180], [0, 115], [161, 21], [0, 180]], [95, 115, 27, 127])


class FakeSerial:
    def __init__(self):
        self.out, self.in_waiting = [], 0

    def write(self, b):
        self.out.append(b.decode("ascii"))

    def read(self, n):
        return b""

    def close(self):
        pass


def linked():
    link = serial_link.SerialLink(enabled=True)
    link.enabled = True
    link.ser, link.device = FakeSerial(), "COMFAKE"
    return link


class StreamChoiceTest(unittest.TestCase):
    """Poses go to a board that runs the IK and has the calibration; angles go to everything else."""
    def hub(self, ik, tool=53.0):
        import hub as H
        h = H.Hub("http://127.0.0.1:1")
        h.link = linked()
        h.link.board_ik = ik
        h.sim.set_tool(tool)
        h.mirror = {"on": True}
        h.armed = True
        return h

    def first_frame(self, h):
        t = threading.Thread(target=h._pump, daemon=True)
        t.start()
        try:
            end = time.time() + 3
            while time.time() < end and not any(o[0] in "@#" for o in h.link.ser.out):
                time.sleep(0.02)
        finally:
            h.stop.set()
            t.join(2)
        return next(o for o in h.link.ser.out if o[0] in "@#")

    def test_a_board_with_the_calibration_gets_the_tip_pose(self):
        h = self.hub("set")
        self.assertEqual(self.first_frame(h)[0], "#")
        self.assertEqual(h.mirror_status()["ik"], "board")

    def test_an_older_sketch_or_a_board_without_the_calibration_gets_joint_angles(self):
        for ik in (None, "missing"):
            h = self.hub(ik)
            self.assertEqual(self.first_frame(h)[0], "@", ik)
            self.assertEqual(h.mirror_status()["ik"], "hub")

    def test_a_different_tool_length_keeps_to_joint_angles_so_the_poses_cannot_mean_something_else(self):
        h = self.hub("set", tool=63.0)
        self.assertEqual(self.first_frame(h)[0], "@")

    def test_the_joint_tests_use_joint_angles(self):
        h = self.hub("set")
        h._mirror_angle = (1, 60.0)
        self.assertEqual(self.first_frame(h)[0], "@")


if __name__ == "__main__":
    unittest.main()
