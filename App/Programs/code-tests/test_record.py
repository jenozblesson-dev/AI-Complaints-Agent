"""The record shows every step and any change made outside the app, and nothing is lost when the app stops half way."""
import os
import re
import sqlite3
import subprocess
import sys
import tempfile
import textwrap
import unittest
from contextlib import closing
from datetime import date
from pathlib import Path

import docx

from helpers import PROJECT, AppTest, DecidingTest
from test_tests_page import right_model

from app import dates, main, record


class Record(DecidingTest):
    def outside(self, *changes, drop=True):
        """Opens the file as somebody with another program would do."""
        with closing(sqlite3.connect(self.cases.database)) as db, db:
            if drop:
                db.execute("DROP TRIGGER IF EXISTS record_no_update")
                db.execute("DROP TRIGGER IF EXISTS record_no_delete")
            for change in changes:
                db.execute(change)

    def first(self):
        found = self.cases.changed_outside()
        return found and found[0]

    def test_one_changed_entry_is_named(self):
        """P3-ACC-03 and K24, for each part of an entry."""
        manager = self.as_("complaints")
        self.assertIn("No entry was changed outside the app.", manager.get("/record").text)
        original = self.cases.database.read_bytes()
        for field, value in (("result", "'Sent to nobody'"), ("time", "'2020-01-01T00:00:00'"), ("done_by", "'Somebody'"), ("complaint", "7"),
                             ("step", "'5. Log '"), ("used", "''"), ("documents", "'x'"), ("full_answer", "'x'"), ("code", "''")):
            self.outside(f"UPDATE record SET {field} = {value} WHERE id = 3")
            with self.subTest(field):
                self.assertEqual(self.first(), 3)
                page = manager.get("/record").text
                self.assertIn("The record was changed outside the app.</strong> The first entry affected is number 3", page)
                self.assertIn("alert", page[page.index("The record was changed") - 40:page.index("The record was changed")])
            self.cases.database.write_bytes(original)
        self.assertIsNone(self.first())

    def test_missing_added_and_moved_entries(self):
        self.as_("headcompliance")
        original, last = self.cases.database.read_bytes(), self.cases.entries()[1]
        for name, changes, number in (
                ("one in the middle", ["DELETE FROM record WHERE id = 4"], 4), ("the first", ["DELETE FROM record WHERE id = 1"], 1),
                ("the last", [f"DELETE FROM record WHERE id = {last}"], last), ("all", ["DELETE FROM record"], 1),
                ("the end too", ["DELETE FROM record", "DELETE FROM record_end"], 1),
                ("a gap that was closed", ["DELETE FROM record WHERE id = 4", "UPDATE record SET id = id - 1 WHERE id > 4"], 4),
                ("one more", ["INSERT INTO record (time, step, result) VALUES ('2027-01-04', '11. Who decides', 'Approved')"], last + 1),
                ("two that changed places", ["UPDATE record SET id = -1 WHERE id = 2", "UPDATE record SET id = 2 WHERE id = 3", "UPDATE record SET id = 3 WHERE id = -1"], 2)):
            self.outside(*changes)
            with self.subTest(name):
                self.assertEqual(self.first(), number)
                self.assertIn("changed outside the app.</strong>", self.as_("headcompliance").get("/record").text)
            self.cases.database.write_bytes(original)

    def test_the_app_goes_on_and_the_change_stays_visible(self):
        self.outside("UPDATE record SET result = 'x' WHERE id = 2")
        self.start()
        self.email("Another one. FW1001", key="two")
        self.assertEqual(self.first(), 2)

    def test_the_app_itself_cannot_change_an_entry(self):
        for change in ("UPDATE record SET result = 'x' WHERE id = 1", "DELETE FROM record WHERE id = 1"):
            with self.assertRaisesRegex(sqlite3.DatabaseError, "cannot be changed or deleted"):
                self.outside(change, drop=False)
        for ask in ("post", "put", "patch", "delete"):
            for place in ("/record", "/record/1", "/complaints/1/record"):
                self.assertIn(getattr(self.as_("complaints"), ask)(place).status_code, (404, 405))
        self.assertIsNone(self.first())

    def test_each_entry_has_what_section_8_asks_for(self):
        self.ready("100")
        self.approve("teamleader")
        entries = {entry["step"]: entry for entry in reversed(self.cases.entries(1)[0])}  # the first of each step
        self.assertEqual({step.partition(".")[0] for step in entries}, {str(n) for n in range(1, 13)})
        for entry in entries.values():
            self.assertTrue(entry["time"] and entry["done_by"] and entry["result"])
        self.assertIn("My payment was late.", entries["1. Receive"]["used"])
        self.assertIn("Withdrawal ID: W011", entries["8. Evidence"]["used"])
        self.assertIn("15 Service standards, version 4", entries["8. Evidence"]["documents"])
        self.assertIn("13 Complaints procedure, version 8", entries["6. Acknowledge"]["documents"])
        self.assertIn(self.client["Main contact"], entries["6. Acknowledge"]["full_answer"])  # the whole message to the client
        self.assertIn("gemma4:e4b", entries["2. Urgent signs"]["done_by"])

    def test_the_filters(self):
        self.email("Another one. FW1001", key="two")
        manager = self.as_("complaints")

        def shown(**filters):
            return re.findall(r"<tr><td>(\d+)</td>.*?(CMP-\d+|All)</span>", manager.get("/record", params=filters).text)
        self.assertEqual({number for _, number in shown()}, {"CMP-0001", "CMP-0002"})
        for typed in ("CMP-0002", "cmp-2", "2", " 0002 "):
            self.assertEqual({number for _, number in shown(complaint=typed)}, {"CMP-0002"})
        self.assertEqual(shown(complaint="Harriet"), [])
        self.assertEqual(shown(day="2020-01-01"), [])
        self.assertEqual(len(shown(day=self.cases.entries()[0][0]["time"][:10])), len(shown()))
        self.assertLess(len(shown(by="Fixed rule")), len(shown()))
        self.assertGreater(len(shown(by="Fixed rule")), 0)
        self.assertNotIn("<script>alert", manager.get("/record", params={"complaint": "<script>alert(1)</script>"}).text)
        self.assertEqual(manager.get("/record", params={"start": -5}).status_code, 200)

    def test_older_entries_are_on_the_next_page(self):
        with closing(self.cases._open()) as db, db:
            for n in range(150):
                self.cases._note(db, None, "11. Who decides", "Fixed rule", f"Entry for the test {n}")
        manager = self.as_("complaints")
        page = manager.get("/record").text
        self.assertEqual(page.count("<tr><td>"), 100)
        older = re.search(r'href="(/record\?[^"]+)">Older entries', page)[1].replace("&amp;", "&")
        self.assertEqual(manager.get(older).text.count("<tr><td>"), self.cases.entries()[1] - 100)
        self.assertIsNone(self.first())

    def test_who_may_read_it(self):
        self.ready("100")
        self.approve("teamleader")
        for name in ("service", "handler1", "handler2", "teamleader", "headservice", "dpo"):
            for place in ("/record", "/complaints/1/record"):
                self.assertEqual(self.as_(name).get(place).status_code, 403)
        for name in ("complaints", "headcompliance"):
            for place in ("/record", "/complaints/1/record"):
                self.assertEqual(self.as_(name).get(place).status_code, 200)

    def test_the_page_for_a_pdf(self):
        """P3-ACC-04: only for a closed complaint, with the letter and every step."""
        self.assertEqual(self.as_("complaints").get("/complaints/1/record").status_code, 404)
        self.ready("100")
        self.approve("teamleader")
        self.assertIn('href="/complaints/1/record"', self.as_("complaints").get("/complaints/1").text)
        page = self.as_("complaints").get("/complaints/1/record").text
        self.assertIn("<h2>Final letter</h2>", page)
        self.assertIn(f"Dear {self.client['Main contact']}", page)
        self.assertIn("No entry was changed outside the app.", page)
        self.assertNotIn("<details>", page)  # what is folded would not be in the PDF
        self.assertEqual(page.count("<tr><td>"), self.cases.entries(1)[1])
        self.assertIn("4 January 2033", page)  # 6 years after it closed
        self.assertIn("4 January 2033", self.as_("complaints").get("/complaints/1").text)
        self.outside("UPDATE record SET result = 'x' WHERE id = 2")
        self.assertIn("changed outside the app.</strong>", self.as_("complaints").get("/complaints/1/record").text)

    def test_an_app_from_before_this_story(self):
        """Its entries stay, and they get their codes once. After that, an entry without a code is a change."""
        entries = [(e["time"], e["complaint"], e["step"], e["done_by"], e["result"], e["full_answer"]) for e in reversed(self.cases.entries()[0])]
        self.outside("DROP TABLE record", "DROP TABLE record_end",
                     "CREATE TABLE record (id INTEGER PRIMARY KEY, time TEXT, complaint INTEGER, step TEXT, done_by TEXT, result TEXT, full_answer TEXT)")
        with closing(sqlite3.connect(self.cases.database)) as db, db:
            db.executemany("INSERT INTO record (time, complaint, step, done_by, result, full_answer) VALUES (?, ?, ?, ?, ?, ?)", entries)
        self.start()
        self.assertEqual(([e["result"] for e in reversed(self.cases.entries()[0])], self.first()), ([e[4] for e in entries], None))
        self.outside("UPDATE record SET code = '' WHERE id = 2")
        self.start()
        self.assertEqual(self.first(), 2)


class Hold(AppTest):
    def test_the_record_never_says_why_a_payment_is_on_hold(self):
        held = [(c, s) for c in self.cases.clients.by_id for s in self.cases.suggestions.history.timeline(c) if s.on_hold]
        self.assertTrue(held)
        for client, step in held:
            self.email(f"Where is my payment? {client}", key=client)
            text = "\n".join(str(value) for entry in self.cases.entries()[0] for value in entry.values())
            self.assertIn(f"{step.id}: on hold", text)
            self.assertNotIn(step.line, text)
            self.assertNotRegex(text, r"(?i)launder|sanction|suspicious")


class Stopped(BaseException):
    """The app is closed at this moment. Nothing in the app catches it, as with a real stop."""


class AfterAStop(AppTest):
    """P3-RUN-02 and K13."""
    MESSAGES = ("E01", "E02", "E06", "E09")

    def everything_once(self, stop_at=None):
        """Handles four practice emails, with a stop at one moment. The moments are before and after each question, email and saved step."""
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder:
            self.folder, moments = Path(folder), 0
            self.start()
            right_model(self.model)
            for name in self.MESSAGES:
                self.cases.box.put_in(name, (main.PRACTICE / f"{name}.eml").read_bytes())

            def moment():
                nonlocal moments
                moments += 1
                if moments == stop_at:
                    raise Stopped
            model, case, send = self.model, self.cases, self.cases.box.send

            class Asked:
                def __getattr__(self, question):
                    def ask(*texts):
                        moment()
                        return getattr(model, question)(*texts)
                    return ask

            def send_it(*email):
                moment()
                send(*email)
                moment()
            note = case._note

            def note_it(*entry, **more):
                note(*entry, **more)
                moment()  # between this entry and the end of the step
            case.model, case.box.send, case._note = Asked(), send_it, note_it
            try:
                case.work()
            except Stopped:
                self.start()  # the same folder, a new start
                self.cases.work()
            rows = [{k: v for k, v in row.items() if k != "id"} for row in self.cases.all()]
            steps = sorted((e["complaint"], e["step"], e["done_by"], e["result"]) for e in self.cases.entries()[0])
            return moments, rows, self.sent(), steps, self.cases.changed_outside()

    def test_a_stop_at_any_moment_changes_nothing(self):
        moments, *right = self.everything_once()
        self.assertGreater(moments, 60)
        self.assertEqual(right[3], None)
        self.assertEqual(sum("acknowledgement" in name for name in right[1]), 4)
        # Every third moment, in a different place each time. EVERY=1 tries all of them
        for stop_at in range(1, moments + 1, int(os.environ.get("EVERY", 3))):
            with self.subTest(stop_at):
                self.assertEqual(self.everything_once(stop_at)[1:], tuple(right))

    def test_the_program_is_really_ended(self):
        """K13: the program ends in the middle of step 8, without any time to tidy up."""
        program = textwrap.dedent("""
            import os, sys
            from pathlib import Path
            sys.path[:0] = [sys.argv[2], sys.argv[2] + "/code-tests"]
            from helpers import PretendModel
            from app import main
            model = PretendModel()
            model.records = lambda *texts: os._exit(9)
            cases = main.everything(Path(sys.argv[1]), model=model)[0]
            cases.box.put_in("E01", (main.PRACTICE / "E01.eml").read_bytes())
            cases.work()""")
        ended = subprocess.run([sys.executable, "-c", program, str(self.folder), str(PROJECT)], capture_output=True, text=True)
        self.assertEqual(ended.returncode, 9, ended.stderr[-500:])
        self.start()
        case = self.cases.all()[0]
        self.assertEqual((case["finished"], case["suggestion"], self.sent()), (False, None, ["CMP-0001 acknowledgement"]))
        self.model.asked.clear()
        self.cases.work()
        questions = [question for question, _ in self.model.asked]
        self.assertEqual(questions[0], "order")  # the first question of step 8. Steps 1 to 7 are not done again
        self.assertTrue(self.cases.all()[0]["finished"])
        self.assertEqual(self.sent(), ["CMP-0001 acknowledgement"])
        self.assertEqual(sum(e["step"] == "6. Acknowledge" for e in self.cases.entries()[0]), 1)
        self.assertIsNone(self.cases.changed_outside())


class Rules(unittest.TestCase):
    def test_versions_and_the_time_to_keep_a_file(self):
        """The version of each Word document in rules.json is the version in the document itself."""
        for name, version in record.VERSIONS.items():
            for file in [*main.LIBRARY.glob(f"{name}.docx"), *PROJECT.glob(f"{name}.docx")]:
                cells = [[c.text for c in row.cells] for table in docx.Document(file).tables for row in table.rows]
                with self.subTest(name):
                    if "Version" in cells[0]:
                        self.assertEqual(cells[1][cells[0].index("Version")], version)
        named = {name for names in dates.RULES["documents_of_each_step"].values() for name in names}
        self.assertLessEqual(named, set(record.VERSIONS))
        self.assertEqual(dates.keep_until(date(2028, 2, 29)), date(2034, 3, 1))


if __name__ == "__main__":
    unittest.main()
