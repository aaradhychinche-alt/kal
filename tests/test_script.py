import unittest

from kal.goal import parse_goal
from kal.script import CallScript, Step, build_script


BROADBAND = parse_goal("cancel my broadband, the router keeps dying, I am not paying for January")
CLAIM = parse_goal("the insurance claim for the bike is stuck, they have not paid the refund")


def labels(script):
    return [step.label for step in script.steps]


def spoken(script):
    return " ".join(script.spoken())


class ShapeTests(unittest.TestCase):
    def test_the_call_opens_identifies_itself_and_closes_for_a_reference(self):
        script = build_script(BROADBAND)
        self.assertEqual(labels(script)[0], "opens")
        self.assertIn("says who it is", labels(script))
        self.assertEqual(labels(script)[-1], "closes")
        self.assertIn("reference number", script.steps[-1].text)
        self.assertIn("AI assistant", script.steps[0].text)

    def test_the_agent_says_it_is_not_a_person(self):
        script = build_script(BROADBAND)
        who = [step for step in script.steps if step.label == "says who it is"][0]
        self.assertIn("not a person", who.text)
        self.assertIn("not a recording", who.text)

    def test_it_offers_something_to_verify_the_caller(self):
        script = build_script(BROADBAND)
        offers = [step for step in script.steps if step.label == "offers"]
        self.assertEqual(len(offers), 1)
        self.assertIn("account number", offers[0].text)

    def test_nothing_in_the_script_is_a_result(self):
        text = spoken(build_script(BROADBAND)).lower()
        for claim in ("reference number is", "agreed to", "the call connected", "outcome"):
            self.assertNotIn(claim, text)


class AskTests(unittest.TestCase):
    def test_a_cancellation_asks_about_the_notice_and_the_advance(self):
        text = spoken(build_script(BROADBAND)).lower()
        self.assertIn("cancel", text)
        self.assertIn("notice period", text)
        self.assertIn("advance", text)
        self.assertIn("january", text)

    def test_a_stuck_claim_asks_about_the_claim_number_and_the_money(self):
        text = spoken(build_script(CLAIM)).lower()
        self.assertIn("claim number", text)
        self.assertIn("refunded", text)
        self.assertNotIn("notice period", text)

    def test_two_different_asks_do_not_get_the_same_questions(self):
        def questions(script):
            return set(step.text for step in script.steps if step.label == "asks")

        cancellation = questions(build_script(BROADBAND))
        claim = questions(build_script(CLAIM))
        self.assertTrue(cancellation)
        self.assertTrue(claim)
        # The opening, the identification and the close are the same call shape;
        # the questions put to the company are not.
        self.assertFalse(cancellation & claim)

    def test_the_reason_the_person_gave_is_on_the_record(self):
        script = build_script(BROADBAND)
        reasons = [step for step in script.steps if step.label == "gives the reason"]
        self.assertEqual(len(reasons), 1)
        self.assertIn("router", reasons[0].text)

    def test_every_point_the_person_made_is_raised(self):
        goal = parse_goal("cancel my broadband, the router keeps dying")
        goal.points = ["the January bill is wrong", "the plan charged more"]
        raises = [step.text for step in build_script(goal).steps if step.label == "raises"]
        self.assertEqual(len(raises), 2)
        self.assertIn("the January bill is wrong", raises[0])

    def test_a_point_that_already_ends_in_a_full_stop_does_not_get_two(self):
        goal = parse_goal("cancel my broadband")
        goal.points = ["The router stops working every day."]
        raises = [step.text for step in build_script(goal).steps if step.label == "raises"]
        self.assertEqual(raises[0], "I also want this on the record: The router stops working every day.")

    def test_a_capitalised_subject_reads_as_part_of_the_sentence(self):
        goal = parse_goal("cancel my broadband")
        goal.subject = "Broadband cancellation and router issue"
        opening = build_script(goal).steps[0].text
        self.assertIn("calling about broadband cancellation and router issue.", opening)

    def test_an_ask_kal_cannot_name_still_gets_plain_questions(self):
        goal = parse_goal("something is wrong with the thing")
        script = build_script(goal)
        self.assertGreater(len(script.steps), 3)
        self.assertEqual(labels(script)[0], "opens")


class DictTests(unittest.TestCase):
    def test_the_dict_is_the_shape_the_page_reads(self):
        data = build_script(BROADBAND).as_dict()
        self.assertEqual(set(data.keys()), {"steps"})
        self.assertEqual(set(data["steps"][0].keys()), {"label", "text"})
        self.assertTrue(all(step["text"] for step in data["steps"]))

    def test_a_company_line_is_added_only_when_there_is_one(self):
        self.assertEqual(labels(build_script(BROADBAND))[0], "opens")
        self.assertEqual(labels(build_script(BROADBAND, company="+918041234567"))[0], "dials")


if __name__ == "__main__":
    unittest.main()
