"""Mirror mode: the real arm follows the virtual arm's joint angles over USB.

No board is needed: the serial port is a fake that records what the hub would write. This checks the hub side (what is sent, when,
and that it stops); the board side was the old sketch, now removed.
"""
import os
import re
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "dashboard"))
import serial_link  # noqa: E402
from sim import armsim as A  # noqa: E402


class FakeSerial:
    def __init__(self):
        self.out = []
        self.in_waiting = 0

    def write(self, b):
        self.out.append(b.decode("ascii"))

    def read(self, n):
        return b""

    def close(self):
        pass


def linked():
    link = serial_link.SerialLink(enabled=True)
    link.enabled = True
    link.ser = FakeSerial()
    link.device = "COMFAKE"
    return link


class FramesTest(unittest.TestCase):
    def test_frame_format(self):
        self.assertEqual(serial_link.encode_pos([90, 45.123, 10, 180], 7), b"@90.00,45.12,10.00,180.00,7*" + self.xor("90.00,45.12,10.00,180.00,7") + b"\n")

    @staticmethod
    def xor(payload):
        c = 0
        for ch in payload.encode("ascii"):
            c ^= ch
        return ("%02X" % c).encode("ascii")

    def test_a_damaged_frame_never_passes_the_checksum(self):
        """The board refuses a frame whose checksum does not match, so a dropped or changed byte cannot read as a valid but wrong pose."""
        line = serial_link.encode_pose([-40, 250, 200, 0], 17).decode("ascii").rstrip("\n")
        body, _, ck = line[1:].partition("*")
        self.assertEqual(serial_link.checksum(body), ck)
        for i in range(len(body)):
            self.assertNotEqual(serial_link.checksum(body[:i] + body[i + 1:]), ck, "dropping byte %d went unnoticed" % i)
            for ch in "0123456789.-,":
                if ch != body[i]:
                    self.assertNotEqual(serial_link.checksum(body[:i] + ch + body[i + 1:]), ck, "changing byte %d went unnoticed" % i)

    def test_unchanged_positions_are_repeated_as_a_heartbeat_not_every_call(self):
        link = linked()
        degs = [90, 90, 90, 90]
        link.update_positions(degs, now=100.00)
        link.update_positions(degs, now=100.02)      # nothing changed, too soon: nothing sent
        link.update_positions(degs, now=100.05)      # still nothing new, still inside the heartbeat
        self.assertEqual(len(link.ser.out), 1)
        link.update_positions(degs, now=100.12)      # heartbeat: the board must keep hearing from us
        self.assertEqual(len(link.ser.out), 2)

    def test_a_move_is_sent_at_once_but_not_faster_than_25_hz(self):
        link = linked()
        link.update_positions([90, 90, 90, 90], now=10.00)
        link.update_positions([91, 90, 90, 90], now=10.01)      # moved, but only 10 ms after the last frame
        self.assertEqual(len(link.ser.out), 1)
        link.update_positions([91, 90, 90, 90], now=10.05)
        self.assertEqual(len(link.ser.out), 2)
        self.assertTrue(link.ser.out[-1].startswith("@91.00,"))

    def test_nothing_is_sent_without_a_port(self):
        link = serial_link.SerialLink(enabled=False)
        link.update_positions([90, 90, 90, 90], now=1.0)       # must not raise
        self.assertFalse(link.connected)


class ArmDegreesTest(unittest.TestCase):
    def test_float_degrees_agree_with_the_rounded_servo_commands(self):
        sim = A.ArmSim()
        sim.angles = tuple(__import__("math").radians(v) for v in (12.4, 100.6, 33.3, 170.2))
        for deg, cmd in zip(sim.servo_degrees(), sim.servo_commands()):
            self.assertAlmostEqual(deg, cmd, delta=0.5)

    def test_an_inverted_servo_is_mirrored_like_the_firmware_does(self):
        sim = A.ArmSim(limits=[[180, 0], [0, 180], [0, 180], [0, 180]])      # a reversed range marks an inverted servo
        sim.angles = tuple(__import__("math").radians(v) for v in (30, 90, 90, 90))
        self.assertAlmostEqual(sim.servo_degrees()[0], 150.0, delta=0.01)

    def test_degrees_stay_inside_0_to_180_and_inside_the_calibrated_limits(self):
        sim = A.ArmSim(limits=[[20, 160]] * 4)
        sim.angles = tuple(__import__("math").radians(v) for v in (0, 90, 180, 170))
        self.assertEqual([round(v) for v in sim.servo_degrees()], [20, 90, 160, 160])

    def test_home_is_the_centre_of_every_servo(self):
        self.assertEqual(A.ArmSim().servo_degrees(), [90.0] * 4)

    def test_stick_speed_scales_the_jog_and_defaults_to_the_firmware_value(self):
        def idle():
            return {"LSX": 0, "LSY": 0, "RSX": 0, "RSY": 0, "A": False, "B": False, "X": False, "Y": False}

        def moved(v):
            sim = A.ArmSim(model="stock", patch=True, rate=60.0)
            if v:
                sim.set_stick_speed(v)
            w = idle()
            w["LSX"] = 1.0
            for _ in range(100):
                sim.step(w, 0.02)
            return sim.pose()[0]
        self.assertEqual(A.ArmSim().chord_sense, 20.0)                 # the firmware's ChordSense: unchanged unless asked
        self.assertGreater(moved(80), moved(None) * 3)                 # the damper (60 deg/s) does not hold a faster stick back here
        with self.assertRaises(ValueError):
            A.ArmSim().set_stick_speed(1000)


class PoseFramesTest(unittest.TestCase):
    """Mirror mode with the inverse kinematics on the board: the hub sends the tool-tip pose and the real arm's calibration."""
    REAL = ([[11, 180], [0, 115], [161, 21], [0, 180]], [95, 115, 27, 127])
    CAL = "!cal 11,180,0,115,161,21,0,180,95,115,27,127\n"

    def test_frame_and_calibration_formats(self):
        self.assertEqual(serial_link.encode_pose([0, 200, 100.5, 0], 3), b"#0.00,200.00,100.50,0.00,3*" + FramesTest.xor("0.00,200.00,100.50,0.00,3") + b"\n")
        self.assertEqual(serial_link.cal_line(*self.REAL) + "\n", self.CAL)

    def test_poses_are_paced_like_angles(self):
        link = linked()
        pose = [0, 200, 100, 0]
        link.update_pose(pose, now=10.00)
        link.update_pose(pose, now=10.02)                      # nothing changed, too soon
        self.assertEqual(len(link.ser.out), 1)
        link.update_pose([0, 200, 101, 0], now=10.03)          # moved but only 30 ms after the last frame
        self.assertEqual(len(link.ser.out), 1)
        link.update_pose([0, 200, 101, 0], now=10.05)
        self.assertTrue(link.ser.out[-1].startswith("#0.00,200.00,101.00,0.00,"))
        link.update_pose([0, 200, 101, 0], now=10.16)          # heartbeat
        self.assertEqual(len(link.ser.out), 3)

    def test_the_board_must_say_it_has_the_calibration_before_poses_are_used(self):
        link = linked()
        self.assertFalse(link.ik_ready)                        # an older sketch never says
        link.ser.in_waiting = 1
        link.ser.read = lambda n: b"mirror ik: supported, calibration missing (the board runs Sam's inverse kinematics)\n"
        link.service(now=5.0)
        self.assertEqual(link.board_ik, "missing")
        self.assertFalse(link.ik_ready)
        link.ser.read = lambda n: b"mirror ik: supported, calibration set (the board runs Sam's inverse kinematics)\n"
        link.service(now=5.1)
        self.assertTrue(link.ik_ready)

    def test_a_board_that_lost_its_calibration_gets_it_again(self):
        link = linked()
        link.set_calibration(*self.REAL)
        self.assertEqual(link.ser.out[-1], self.CAL)           # given at once when the port is open
        link.ser.out.clear()
        link.ser.in_waiting = 1
        link.ser.read = lambda n: b"mirror ik: supported, calibration missing\n"                # e.g. the board reset
        link.service(now=7.0)
        self.assertEqual(link.ser.out, [self.CAL])

    def test_without_a_calibration_nothing_is_sent_to_a_board_that_lost_it(self):
        link = linked()
        link.ser.in_waiting = 1
        link.ser.read = lambda n: b"mirror ik: supported, calibration missing\n"
        link.service(now=7.0)
        self.assertEqual(link.ser.out, [])


if __name__ == "__main__":
    unittest.main()
