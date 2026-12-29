import unittest

from kal.goal import find_action, is_actionable, parse_goal


class GoalParserTests(unittest.TestCase):
    def test_the_example_from_the_readme(self):
        goal = parse_goal(
            "cancel my broadband, the router keeps dying, I am not paying for January"
        )
        self.assertEqual(goal.action, "cancel")
        self.assertIn("broadband", goal.subject)
        self.assertIn("january", goal.months)
        self.assertTrue(goal.reason)
        self.assertTrue(is_actionable(goal))

    def test_hinglish_action_is_understood(self):
        goal = parse_goal("mera broadband band karo, router kharab hai")
        self.assertEqual(goal.action, "cancel")
        self.assertTrue(is_actionable(goal))

    def test_refund_is_not_read_as_cancel(self):
        goal = parse_goal("refund the wrong charge on my electricity bill")
        self.assertEqual(goal.action, "refund")
        self.assertIn("electricity", goal.subject)

    def test_months_are_collected(self):
        goal = parse_goal("dispute the october and november charges on my card")
        self.assertEqual(goal.action, "dispute")
        self.assertEqual(goal.months, ["october", "november"])

    def test_nonsense_is_not_actionable(self):
        goal = parse_goal("hello")
        self.assertEqual(goal.action, "")
        self.assertFalse(is_actionable(goal))

    def test_empty_request_does_not_crash(self):
        goal = parse_goal("")
        self.assertEqual(goal.action, "")
        self.assertFalse(is_actionable(goal))

    def test_describe_is_readable(self):
        goal = parse_goal("cancel my broadband, the router keeps dying")
        text = goal.describe()
        self.assertIn("Action: cancel", text)
        self.assertIn("About:", text)

    def test_find_action_matches_phrases(self):
        self.assertEqual(find_action("please disconnect the line"), "cancel")
        self.assertEqual(find_action("paisa wapas do"), "refund")
        self.assertEqual(find_action("nothing here"), "")


class SentenceTests(unittest.TestCase):
    def test_the_goal_becomes_a_spoken_sentence(self):
        goal = parse_goal("cancel my broadband, the router keeps dying, I am not paying for January")
        line = goal.sentence()
        # The caller is named first, then the subject: this is the opening line
        # of the call, so it has to say who is ringing before it says why.
        self.assertTrue(line.startswith("Namaste, main Kal bol raha hoon."), line)
        self.assertIn("ke baare mein baat karni hai", line)
        self.assertNotIn("|", line)
        self.assertNotIn("Action:", line)

    def test_a_goal_with_nothing_parsed_says_so(self):
        line = parse_goal("").sentence()
        self.assertTrue(line.startswith("Namaste, main Kal bol raha hoon."), line)
        self.assertIn("Ek zaroori baat karni hai", line)


if __name__ == "__main__":
    unittest.main()
