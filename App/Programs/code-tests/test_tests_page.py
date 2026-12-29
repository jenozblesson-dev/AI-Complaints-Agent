"""The Tests page. A pretend model takes the place of Gemma."""
import json
import unittest
from datetime import date
from pathlib import Path

import openpyxl
from helpers import PROJECT, AppTest

from app import reader, testing

ANSWERS = {row["Message"]: row for row in testing._sheet(PROJECT / "tests" / "practice-answers.xlsx", "Answers")}
MESSAGES = {row["Message"]: row for row in testing._sheet(PROJECT / "tests" / "practice-answers.xlsx", "Messages")}
RECORDS = json.loads((PROJECT / "tests" / "practice-records.json").read_text(encoding="utf-8"))["records"]
BANDS = {short: long for long, short in testing.BANDS.items()}
TODAY = date(2027, 1, 4)


def right_model(model):
    """Makes the pretend model say what the answer file says."""
    def name(text):
        return next(n for n, m in MESSAGES.items() if " ".join(m["Text"].split())[:40] in " ".join(text.split()))
    row = lambda text: ANSWERS[name(text)]
    yes = lambda text, key: "yes" if row(text)[key] else "no"
    model.says |= {
        # In the chat, the model gets one message at a time. Only C02 has danger in it, and C10 only asks a question
        "danger": lambda t: ("yes" if "feel safe" in t else "no", "", "{}"),
        "chat_turn": lambda t: ("asks something else" if "what time do you open" in t or "when I can ring" in t else "answers", "{}"),
        "complaint": lambda t: (row(t)["Complaint?"].lower(), "", "{}"),
        "kind": lambda t: (row(t)["Type"], "", "{}"), "personal_data": lambda t: (yes(t, "Personal data?"), "", "{}"),
        "support": lambda t: ([row(t)["Support note"]] if row(t)["Support note"] else [], "{}")}

    def records(text, kind, lines):
        model.now = name(text)
        return RECORDS[model.now], "{}"

    def verdict(text, lines, rules):
        says = {"Accept": "mistake", "Reject": "no mistake"}.get(row(text)["Outcome"], "not shown")
        return {"answer": says, "record": lines[0][0], "rule": "none", "reason": "Because."}, "{}"

    model.records, model.verdict = records, verdict
    model.band = lambda text, findings, is_person: (BANDS[row(text)["Band for upset and trouble"]], "Because.", "{}")


class TestRuns(AppTest):
    def run_it(self):
        right_model(self.model)
        run = self.tests.start(TODAY, wait=True)
        return run, self.tests.results(run)

    def test_every_part_of_every_message_is_marked(self):
        """P3-TST-01, and P3-INT-04 for the 10 practice chats. With a model that is always right, everything passes."""
        run, rows = self.run_it()
        self.assertEqual((self.tests.runs()[0]["state"], self.tests.runs()[0]["done"]), ("Finished", 30))
        self.assertEqual([(r["message"], r["part"]) for r in rows if r["result"] == "Fail"], [])
        self.assertEqual({r["message"] for r in rows}, set(ANSWERS))
        self.assertEqual({r["part"] for r in rows}, set(testing.PARTS))
        self.assertEqual(self.cases.all(), [])  # the real list does not change
        page = self.sign_in("complaints").get(f"/tests/{run}").text
        for part in ("30 of 30 messages", "gemma4:e4b", "Mistakes that may never happen"):
            self.assertIn(part, page)

    def test_a_missed_complaint_and_a_missed_danger_are_named(self):
        right_model(self.model)
        self.model.says["complaint"] = self.model.says["personal_data"] = ("no", "", "{}")
        self.model.says["danger"] = ("no", "", "{}")
        rows = self.tests.results(self.tests.start(TODAY, wait=True))
        never = dict(self.tests.never(rows))
        self.assertEqual(len(never['Complaints treated as "not a complaint"']), 26)
        self.assertNotIn("Band", {r["part"] for r in rows})  # an AI mistake is counted once

    def test_the_owner_changes_a_result(self):
        """P3-TST-02"""
        run, rows = self.run_it()
        browser, wrong = self.sign_in("complaints"), next(r for r in rows if r["part"] == "Client")
        self.tests.change(wrong["id"], "Fail", "A test", "Somebody")
        with self.tests._open() as db:
            db.execute("UPDATE test_results SET suggested = 'Fail' WHERE id = ?", [wrong["id"]])
        page = browser.post(f"/tests/results/{wrong['id']}", data={"result": "Pass", "reason": ""}).text
        self.assertIn("Please give a reason for the change.", page)
        page = browser.post(f"/tests/results/{wrong['id']}", data={"result": "Pass", "reason": "The chat is not built yet"}).text
        self.assertIn("Suggested: Fail. Julian Okoro: The chat is not built yet", page)
        client = testing.scores(self.tests.results(run))[0]
        self.assertEqual(client[1], client[2])

    def test_without_the_model_and_after_closing_the_app(self):
        self.model.stopped = True
        self.tests.start(TODAY, wait=True)
        self.assertEqual(self.tests.runs()[0]["state"], "Stopped, because the AI model is not running")
        with self.tests._open() as db:
            db.execute("UPDATE test_runs SET state = 'Running'")
        with self.assertRaises(testing.CannotRun):
            self.tests.start(TODAY)
        self.start()
        self.assertEqual(self.tests.runs()[0]["state"], "Stopped, because the app was closed")

    def test_only_the_complaints_manager(self):
        for name in ("teamleader", "service", "headservice"):
            self.assertEqual(self.sign_in(name).get("/tests").status_code, 403)
            self.assertEqual(self.sign_in(name).post("/tests", data={"today": "2027-01-04"}).status_code, 403)

    def test_another_today_only_in_a_test(self):
        """P3-TST-04"""
        self.assertEqual(self.cases.today, TODAY)
        self.assertIn("bank holidays", self.sign_in("complaints").post("/tests", data={"today": "2031-01-04"}).text)
        right_model(self.model)
        self.tests.start(date(2027, 1, 11), wait=True)
        self.assertEqual((self.tests.runs()[0]["today"], self.cases.today), ("2027-01-11", TODAY))


class AnotherSet(AppTest):
    """The final test is a folder of its own, with clients that the app does not know. This one is made up here, from two practice messages."""

    def setUp(self):
        super().setUp()
        self.tests.folder = self.folder / "tests"
        self.set = self.tests.folder / "final"
        (self.set / "messages").mkdir(parents=True)
        data = PROJECT / "data"
        mail = (data / "practice-complaints" / "E03.eml").read_text(encoding="utf-8")
        (self.set / "messages" / "F01.eml").write_text(mail.replace("FW1005", "FW2199"), encoding="utf-8")
        self.copy(data / "extra-clients.xlsx", "clients.xlsx", {"FW2003": "FW2199", "Morag Kinloch": "Tess Tern"}, only=("FW2199",))
        self.copy(data / "client-contacts.xlsx", "contacts.xlsx", {"FW2003": "FW2199", "Morag Kinloch": "Tess Tern"}, only=("FW2199",))
        self.copy(data / "client-history.xlsx", "history.xlsx", {"FW1005": "FW2199"})
        self.copy(PROJECT / "tests" / "practice-answers.xlsx", "answers.xlsx", {"E03": "F01", "C01": "F02", "FW1005": "FW2199"}, only=("F01", "F02"))
        self.copy(data / "practice-complaints" / "chats.xlsx", "messages/chats.xlsx", {"C01": "F02"}, only=("F02",))
        (self.set / "records.json").write_text(json.dumps({"records": {"F01": RECORDS["E03"], "F02": RECORDS["C01"]}}), encoding="utf-8")

    def copy(self, file, name, change, only=()):
        """A copy with other words in it. `only` keeps the heading and the rows that have one of these in them."""
        book = openpyxl.load_workbook(file)
        for sheet in book:
            for row in sheet.iter_rows():
                for cell in row:
                    cell.value = change.get(cell.value, cell.value)
            if only and sheet.title != "About":
                for number in range(sheet.max_row, 1, -1):
                    if not set(only) & {c.value for c in sheet[number]}:
                        sheet.delete_rows(number)
        book.save(self.set / name)

    def test_it_runs_with_its_own_clients_and_history(self):
        right_model(self.model)
        MESSAGES["F01"], ANSWERS["F01"], RECORDS["F01"] = MESSAGES["E03"], ANSWERS["E03"], RECORDS["E03"]
        self.addCleanup(lambda: [found.pop("F01") for found in (MESSAGES, ANSWERS, RECORDS)])
        browser = self.sign_in("complaints")
        self.assertIn("<option>final</option>", browser.get("/tests").text)
        run = self.tests.start(TODAY, "final", wait=True)
        rows = self.tests.results(run)
        self.assertEqual((self.tests.runs()[0]["state"], self.tests.runs()[0]["done"], self.tests.runs()[0]["kind"]), ("Finished", 2, "final"))
        self.assertEqual([(r["message"], r["part"], r["said"], r["why"]) for r in rows if r["result"] == "Fail"], [])
        self.assertEqual({(r["message"], r["said"]) for r in rows if r["part"] == "Client"}, {("F01", "FW2199"), ("F02", "FW1004")})
        self.assertNotIn("FW2199", self.cases.clients.by_id)  # the app itself never gets these clients
        self.assertEqual(self.cases.all(), [])
        self.assertIn("2 of 2 messages", browser.get(f"/tests/{run}").text)

    def refused(self, words):
        with self.assertRaises(testing.CannotRun) as error:
            self.tests.start(TODAY, "final")
        self.assertIn(words, str(error.exception))
        self.assertEqual(self.tests.runs(), [])

    def test_files_that_do_not_fit_together_stop_it_before_the_start(self):
        """The final messages stay unseen by the app, so a mistake in the files must not use up the test."""
        (self.set / "messages" / "F03.eml").write_bytes((self.set / "messages" / "F01.eml").read_bytes())
        self.refused("F03 has no answer")
        (self.set / "messages" / "F03.eml").unlink()
        (self.set / "records.json").write_text('{"records": {"F01": ["W999"]}}', encoding="utf-8")
        self.refused("F01 names a record that is not in the history")
        (self.set / "history.xlsx").unlink()
        self.refused("no file for: history")

    def test_a_name_that_is_not_a_folder_there(self):
        for name in ("../data", "other", ""):
            page = self.sign_in("complaints").post("/tests", data={"today": "2027-01-04", "name": name or "x"}).text
            self.assertIn("There is no set with this name", page)


class TheTestsFolder(AppTest):
    def test_k14_the_agent_works_without_it(self):
        """P3-TST-03: without the tests folder, 3 complaints are still handled, and no other file of the app names it."""
        self.tests.folder = self.folder / "moved away"
        self.model.says["records"] = (["W012"], "{}")
        for number in range(3):
            self.email(f"Client FW1005. Late {number}.", key=str(number))
        self.assertTrue(all(case["finished"] for case in self.cases.all()))
        self.assertIn("were not found", self.sign_in("complaints").post("/tests", data={"today": "2027-01-04"}).text)
        for file in (PROJECT / "app").glob("*.py"):
            if file.name not in ("testing.py", "main.py"):
                self.assertNotIn("practice-answers", file.read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
