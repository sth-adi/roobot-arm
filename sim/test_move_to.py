"""Go to a point: 'move to x 100 y 250 z 200' becomes a move_to job. The numbers are the person's; the AI never supplies them."""
import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "dashboard"))
sys.path.insert(0, os.path.join(ROOT, "sim"))
import contract as C  # noqa: E402
import interface as I  # noqa: E402
import test_jobs as TJ  # noqa: E402


def door(decide=None):
    arm = TJ.Arm()
    return I.Frontdoor(TJ.store(), arm, lambda: dict(arm.pose), decide=decide), arm


def say(f, text):
    return f.request({"v": 1, "id": "r", "text": text})


class Parse(unittest.TestCase):
    def test_forms_people_type(self):
        for text in ("move to x 100 y 250 z 80", "go to (100, 250, 80)", "move to 100 250 80 mm", "move to 10 25 8 cm", "go to x=100, y=250, z=80"):
            a = C.parse_move_to(text)
            self.assertEqual((a["x"], a["y"], a["z"]), (100.0, 250.0, 80.0), text)

    def test_angle_is_optional(self):
        self.assertNotIn("angle", C.parse_move_to("move to x 0 y 250 z 100"))
        self.assertEqual(C.parse_move_to("move to x 0 y 250 z 100 angle 30")["angle"], 30.0)

    def test_not_a_coordinate_request(self):
        for text in ("fetch key 2", "move up 2 cm", "go home", "move key 1 to the tray"):
            self.assertIsNone(C.parse_move_to(text), text)

    def test_incomplete_or_out_of_range_is_refused_with_the_reason(self):
        for text in ("move to x 100 y 200", "go to x 9000 y 0 z 50", "move to x 100 y 200 z 5", "move to x 100 y 200 z 900"):
            with self.assertRaises(C.ContractError, msg=text):
                C.parse_move_to(text)

    def test_validate_action_checks_the_numbers(self):
        self.assertEqual(C.validate_action({"action": "move_to", "x": 1, "y": 2, "z": 30})["z"], 30.0)
        for bad in ({"action": "move_to", "x": 1, "y": 2}, {"action": "move_to", "x": float("nan"), "y": 2, "z": 30}, {"action": "move_to", "x": "1", "y": 2, "z": 30}):
            with self.assertRaises(C.ContractError):
                C.validate_action(bad)


class Door(unittest.TestCase):
    def test_typed_point_is_confirmed_then_moves_without_the_ai(self):
        called = []
        f, arm = door(decide=lambda *a: called.append(1))
        r = say(f, "move to x 40 y 260 z 240")
        self.assertEqual((r["kind"], r["by"], called), ("confirm", "coordinates", []))
        self.assertEqual(arm.ran, [])                                      # nothing moved before the yes
        r = say(f, "yes")
        self.assertEqual(r["kind"], "started")
        self.assertEqual(f.runner.wait(10)["status"], "done")
        self.assertEqual((arm.pose["x"], arm.pose["y"], arm.pose["z"]), (40.0, 260.0, 240.0))

    def test_no_cancels(self):
        f, arm = door()
        say(f, "move to x 40 y 260 z 240")
        self.assertEqual(say(f, "no")["kind"], "answer")
        self.assertEqual(arm.ran, [])

    def test_a_button_or_page_can_send_the_point_directly(self):
        f, arm = door()
        r = f.request({"action": "move_to", "x": 10, "y": 255, "z": 245})
        self.assertEqual(r["kind"], "started")
        f.runner.wait(10)
        self.assertEqual(arm.pose["x"], 10.0)

    def test_a_partial_point_asks_instead_of_guessing(self):
        f, arm = door()
        r = say(f, "move to x 100 y 200")
        self.assertEqual(r["kind"], "question")
        self.assertIn("x, y and z", r["message"])
        self.assertEqual(arm.ran, [])

    def test_out_of_range_never_reaches_the_arm(self):
        f, arm = door()
        self.assertEqual(say(f, "go to x 9000 y 0 z 50")["kind"], "question")
        self.assertEqual(arm.ran, [])

    def test_an_unreachable_point_fails_with_the_planners_reason(self):
        f, arm = door()
        f.request({"action": "move_to", "x": 590, "y": 590, "z": 480})
        st = f.runner.wait(10)
        self.assertEqual(st["status"], "failed")
        self.assertEqual(arm.ran, [])

    def test_the_ai_cannot_choose_move_to(self):
        f, arm = door(decide=lambda *a: {"action": "move_to", "x": 1, "y": 2, "z": 30, "by": "groq"})
        r = say(f, "put the arm somewhere nice")
        self.assertEqual(r["kind"], "question")
        self.assertEqual(arm.ran, [])


if __name__ == "__main__":
    unittest.main()
