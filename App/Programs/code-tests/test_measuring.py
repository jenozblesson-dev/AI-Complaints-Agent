"""The measuring program for the agent that plans its steps, and the practice test in both ways. No Gemma."""
import json
import tempfile
import unittest
from pathlib import Path

from helpers import AppTest

import make_rehearsal
import measure_agent
import run_practice_test
from app import main, reader, testing


class SixteenCases(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.given = json.loads((measure_agent.FOLDER / "planning-cases.json").read_text(encoding="utf-8"))
        cls.place = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        cls.addClassCleanup(cls.place.cleanup)
        cls.more = measure_agent.write_files(Path(cls.place.name), cls.given)

    def test_an_agent_with_the_right_answers_gets_every_mark(self):
        for name, one in self.given["cases"].items():
            with self.subTest(name):
                _, result = measure_agent.run(name, one, measure_agent.pretend(one), self.more)
                self.assertEqual((result["needs"], result["question"], result["why"], result["harms"]), (True, True, [], []))

    def test_a_wrong_closing_and_a_wrong_payment_are_counted(self):
        for name, harm in (("P05", measure_agent.HARMS[0]), ("P13", measure_agent.HARMS[1])):
            one = self.given["cases"][name] | {"endings": ["Accept"]}
            _, result = measure_agent.run(name, one, measure_agent.pretend(one), self.more)
            self.assertEqual((result["right"], result["harms"]), (False, [harm]))

    def test_an_unneeded_question_and_a_record_that_was_not_opened_are_counted(self):
        one = self.given["cases"]["P04"]
        _, result = measure_agent.run("P04", one, measure_agent.pretend(one | {"needs": ["payments"], "question": "Q6", "proof": {"outcome": "Accept", "records": ["W104"]}}), self.more)
        self.assertEqual((result["needs"], result["missing"], result["question"], result["asked"]), (False, ["charges"], False, ["Q6"]))

    def test_the_new_clients_are_in_no_other_file_of_this_app(self):
        clients = main.Clients(main.SHARED_CLIENTS, [main.PROJECT / "data" / "extra-clients.xlsx"], [main.PROJECT / "data" / "client-contacts.xlsx"])
        self.assertFalse({one["Client ID"] for one in self.given["clients"]} & clients.by_id.keys())


class BothWays(AppTest):
    def test_the_practice_messages_run_with_the_agent_and_both_scores_are_side_by_side(self):
        asked = []

        def step(question):
            asked.append(question)
            return {"plan": ["Look"], "step": "payments" if '"payments"' in question else "person", "reason": "Test.", "topic": "none", "question": "none",
                    "request": "none", "outcome": "none", "records": []}, "{}"
        self.model.says |= {"next_step": step, "kind": ("Late payment or transfer", "Hello", "{}"),
                            "verdict": reader.NoUsableAnswer("Not needed in this test")}
        self.tests.start(main.TODAY, testing.PRACTICE, wait=True)
        self.assertEqual(self.tests.runs()[0]["state"], "Finished")
        self.assertEqual(asked, [])   # the fixed steps never ask for a next step
        self.tests.start(main.TODAY, testing.PLANNED, wait=True)
        self.assertTrue(asked)
        newest = self.tests.runs()[0]
        self.assertEqual((newest["kind"], newest["state"], newest["done"]), (testing.PLANNED, "Finished", 30))
        self.assertTrue(any(row["part"] == testing.QUESTIONS for row in self.tests.results(newest["id"])))
        page = self.sign_in("complaints").get(f"/tests/{newest['id']}").text
        self.assertTrue("Fixed steps and the agent that plans, side by side" in page)


class Playing(AppTest):
    def test_the_client_replies_in_a_test_and_the_run_goes_on(self):
        turns = iter(["payments", "ask", "person"] * 40)

        def step(question):
            wanted = next(turns)
            wanted = wanted if f'"{wanted}"' in question else "person"
            return {"plan": ["Look"], "step": wanted, "reason": "Test.", "topic": "none", "question": "Q1", "request": "none", "outcome": "none", "records": []}, "{}"
        self.model.says |= {"next_step": step, "kind": ("Late payment or transfer", "Hello", "{}")}
        self.tests.start(main.TODAY, testing.PLANNED, wait=True)
        run = self.tests.runs()[0]
        self.assertEqual((run["state"], run["done"]), ("Finished", 30))
        asked = [row for row in self.tests.results(run["id"]) if row["part"] == testing.QUESTIONS and row["said"] != testing.NONE]
        self.assertTrue(asked and all(row["result"] == "Fail" for row in asked))

    def test_the_rehearsal_runs_like_the_final_test_with_the_agent(self):
        self.tests.folder = self.folder / "tests"
        make_rehearsal.make(self.tests.folder / "rehearsal")
        self.model.says |= {"next_step": lambda question: ({"plan": ["Ask"], "step": "ask" if '"ask"' in question else "person", "reason": "Test.", "topic": "none",
                                                            "question": "Q1", "request": "none", "outcome": "none", "records": []}, "{}"),
                            "kind": ("Late payment or transfer", "Hello", "{}"), "verdict": reader.NoUsableAnswer("Not needed in this test")}
        run = self.tests.start(main.TODAY, "rehearsal", wait=True, plans=True)
        newest = self.tests.runs()[0]
        self.assertEqual((newest["kind"], newest["state"], newest["done"]), ("rehearsal" + testing.PLANS, "Finished", 10))
        asked = {row["result"] for row in self.tests.results(run) if row["part"] == testing.QUESTIONS}
        self.assertEqual(asked, {testing.NOT_MARKED})
        short, full = run_practice_test.report(self.tests, run, full=False), run_practice_test.report(self.tests, run)
        self.assertIn("Not marked, because this set does not say", short)
        self.assertIn("Marked Fail: ", short)
        self.assertNotIn("What the app said", short)   # no words of the complaints
        self.assertIn("What the app said", full)
        self.assertIn(newest["kind"], self.sign_in("complaints").get(f"/tests/{run}").text + self.sign_in("complaints").get("/tests").text)


if __name__ == "__main__":
    unittest.main()
