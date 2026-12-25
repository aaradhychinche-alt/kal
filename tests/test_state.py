import unittest

from kal.state import CallState, Speaker, Stage


class CallStateTests(unittest.TestCase):
    def test_new_call_starts_empty_and_open(self):
        call = CallState(goal="cancel broadband")
        self.assertEqual(call.stage, Stage.NEW)
        self.assertEqual(call.turns, [])
        self.assertFalse(call.is_finished())

    def test_turns_are_recorded_in_order(self):
        call = CallState(goal="cancel broadband")
        call.add_turn(Speaker.IVR, "press one for billing")
        call.add_turn(Speaker.KAL, "one")
        call.add_turn(Speaker.HUMAN, "how can I help")
        self.assertEqual([turn.speaker for turn in call.turns],
                         [Speaker.IVR, Speaker.KAL, Speaker.HUMAN])
        self.assertEqual(call.last_human_turn().text, "how can I help")

    def test_turns_are_timestamped(self):
        call = CallState(goal="cancel broadband")
        turn = call.add_turn(Speaker.KAL, "hello")
        self.assertTrue(turn.at)

    def test_stage_moves_forward(self):
        call = CallState(goal="cancel broadband")
        call.move_to(Stage.PLANNING)
        call.move_to(Stage.DIALLING)
        call.move_to(Stage.IVR)
        self.assertEqual(call.stage, Stage.IVR)

    def test_finishing_with_an_outcome_marks_done(self):
        call = CallState(goal="cancel broadband")
        call.move_to(Stage.NEGOTIATING)
        call.finish("cancelled from 1 February", "SR-4471")
        self.assertEqual(call.stage, Stage.DONE)
        self.assertEqual(call.reference, "SR-4471")
        self.assertIn("Reference: SR-4471", call.summary())

    def test_finishing_without_an_outcome_marks_failed(self):
        call = CallState(goal="cancel broadband")
        call.finish("")
        self.assertEqual(call.stage, Stage.FAILED)

    def test_finished_call_refuses_new_turns(self):
        call = CallState(goal="cancel broadband")
        call.finish("cancelled", "SR-1")
        with self.assertRaises(ValueError):
            call.add_turn(Speaker.HUMAN, "one more thing")

    def test_finished_call_refuses_a_second_finish(self):
        call = CallState(goal="cancel broadband")
        call.finish("cancelled", "SR-1")
        with self.assertRaises(ValueError):
            call.finish("cancelled again", "SR-2")

    def test_summary_names_the_goal_and_the_count(self):
        call = CallState(goal="cancel broadband", target="+91 20 4000 0000")
        call.add_turn(Speaker.KAL, "hi")
        summary = call.summary()
        self.assertIn("Goal: cancel broadband", summary)
        self.assertIn("Called: +91 20 4000 0000", summary)
        self.assertIn("Turns: 1", summary)


if __name__ == "__main__":
    unittest.main()
