import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "dashboard"))
import preflight as P  # noqa: E402

FWD = {"requires": {"key_in": "box2"}, "ends": {"key_on": "tray"}}
REV = {"requires": {"key_on": "tray"}, "ends": {"key_in": "box2"}}
PLAN = {"sequence": "box2_to_tray"}


def st(**keys):
    return {"keys": {k[1:]: v for k, v in keys.items()}, "holding": False}




class QuickCommandTest(unittest.TestCase):
    def act(self, text):
        r = P.keyword_action(text)
        return (r["action"], r.get("on")) if r else None

    def test_commands(self):
        self.assertEqual(self.act("go to home position"), ("go_home", None))
        self.assertEqual(self.act("return to the default pose"), ("go_home", None))
        self.assertEqual(self.act("stop"), ("stop", None))
        self.assertEqual(self.act("STOP!! halt now"), ("stop", None))
        self.assertEqual(self.act("turn the magnet on"), ("magnet", True))
        self.assertEqual(self.act("switch magnet off"), ("magnet", False))
        self.assertEqual(self.act("release it"), ("magnet", False))
        self.assertEqual(self.act("where is key 2?"), ("status", None))

    def test_key_moves_are_not_quick_commands(self):
        self.assertIsNone(self.act("put key 2 on the tray"))
        self.assertIsNone(self.act("take the key from box 1 back home"))     # a key move, not "go home"
        self.assertIsNone(self.act("bring me the key?"))

    def test_stop_is_decided_locally(self):
        self.assertTrue(P.is_stop("please stop"))
        self.assertFalse(P.is_stop("go home"))




class FreeMovementTest(unittest.TestCase):
    POSE = {"x": 0.0, "y": 200.0, "z": 100.0, "angle": 0.0}

    def test_parse(self):
        self.assertEqual(P.parse_move("move up 2 cm"), {"dx": 0.0, "dy": 0.0, "dz": 20.0})
        self.assertEqual(P.parse_move("go left 5mm and down 1 cm"), {"dx": -5.0, "dy": 0.0, "dz": -10.0})
        self.assertEqual(P.parse_move("raise 30 millimetres"), {"dx": 0.0, "dy": 0.0, "dz": 30.0})

    def test_needs_a_number_and_unit_and_no_key_words(self):
        self.assertIsNone(P.parse_move("go back"))
        self.assertIsNone(P.parse_move("move up a bit"))
        self.assertIsNone(P.parse_move("move up 2"))                                   # no unit: ambiguous, never guessed
        self.assertIsNone(P.parse_move("put the key back"))
        self.assertIsNone(P.parse_move("move the key 2 cm to the left"))               # keys only ever use taught sequences
        self.assertIsNone(P.parse_move("bring key 2 back from the tray, up 3 cm"))



    def test_through_keyword_action(self):
        self.assertEqual(P.keyword_action("move up 2 cm")["action"], "move_by")
        self.assertEqual(P.keyword_action("put key 2 back")["action"] if P.keyword_action("put key 2 back") else None, None)

    def test_undo_reverses_the_last_nudge(self):
        last = {"dx": 0.0, "dy": 0.0, "dz": 80.0}
        for text in ("move it back", "undo", "put it back", "reverse that", "go back"):
            r = P.keyword_action(text, last)
            self.assertEqual((r["action"], r["dx"], r["dy"], r["dz"]), ("move_by", 0.0, 0.0, -80.0), text)
        self.assertEqual(P.undo_move("move it back", {"dx": -5, "dy": 0, "dz": 10})["dx"], 5.0)

    def test_undo_needs_a_nudge_and_stays_out_of_the_way(self):
        last = {"dx": 0.0, "dy": 0.0, "dz": 80.0}
        self.assertIsNone(P.undo_move("move it back", None))                              # last thing was not a nudge
        self.assertIsNone(P.keyword_action("undo", None))
        self.assertIsNone(P.undo_move("put key 2 back", last))                            # keys only ever use taught sequences
        self.assertIsNone(P.undo_move("return the key to the tray", last))
        self.assertEqual(P.keyword_action("go back to home", last)["action"], "go_home")
        self.assertEqual(P.keyword_action("move back 2 cm", last)["dy"], -20.0)           # a new move with a distance, not an undo
        self.assertIsNone(P.undo_move("undo", {"dx": "x", "dy": 0, "dz": 0}))




if __name__ == "__main__":
    unittest.main()
