"""The Tests page behind the scenes: runs a set of messages the whole way and marks every part, and runs the 24 fixed checks.

The 30 practice messages are always there. Another set, such as the final test, is a folder inside the tests folder. It has the same kinds
of files as the practice messages: emails (.eml), chats.xlsx, and files that end in clients.xlsx, contacts.xlsx, history.xlsx, answers.xlsx
and records.json. Bank rates (rates.xlsx) are optional. It stays closed until somebody chooses it here.

Only this file opens the tests folder. The messages go into a separate, empty copy of the app, so nothing in the real list of
complaints changes. In a practice chat, a script types the answers of the client, so every run is the same.
"""
import json
import logging
import sqlite3
import tempfile
import threading
from contextlib import closing
from datetime import date, datetime, timezone
from decimal import Decimal
from pathlib import Path

import openpyxl

from app import checks, dates, mailbox, reader
from app.approval import approvers
from app.cases import BY_AGENT
from app.chat import CLIENT, OPEN, PASSED, SUMMARY, Chats
from app.letters import Letters
from app.suggest import ACCEPT, OFFER, PERSON, REJECT

FIXED = ["Client", "Deadlines", "Money lost and interest", "Approver"]
CLOSING, BY_ITSELF, BY_PERSON = "Closing", "The agent", "A person"  # a wrong closing is never allowed, but a person too many is safe
AI = ["Complaint or not", "Type", "Danger", "Extra support", "Personal data", "Outcome", "Band", "Letter"]
PARTS = [*FIXED, CLOSING, *AI]
OUTCOMES = {ACCEPT: "Accept", OFFER: "Offer without accepting", REJECT: "Reject", PERSON: PERSON}
BANDS = {"": "None", "Apology only, or under 100 pounds": "Under 100", "100 to 300 pounds": "100 to 300",
         "Above 300 and up to 750 pounds": "Above 300 to 750", "Above 750 and up to 1,500 pounds": "Above 750 to 1500",
         "No band. A person must judge this": "A person must judge this"}
WHO = {"complaints": "Complaints Manager", "teamleader": "Customer Services team leader", "headservice": "Head of Customer Services",
       "headcompliance": "Head of Compliance"}
# The column of chats.xlsx that answers each question of the chat
ANSWERS = {"about": "First message", "happened": "What happened", "when": "When", "product": "Product", "wants": "What the client wants",
           "name": "Name", "client_id": "Client ID", "detail": "One more detail"}
PRACTICE, CHECKS = "Practice messages", "Fixed checks"
PLANNED = "Practice messages, the agent plans its steps"
QUESTIONS, NONE = "Questions to the client", "None"
PLANS, NOT_MARKED = ", the agent plans its steps", "Not marked"  # another set does not say which questions are right
# In a test the client replies at once: this one where the question makes sense, and "I don't know" everywhere else
REPLIES, NEEDED = {"C07": "No, only once."}, {"C07": ["Q4"]}
# What the answer file must have
COLUMNS = ["Client", "Complaint?", "Type", "Type also accepted", "Support note", "Danger?", "Personal data?", "Outcome", "Money lost (pounds)", "Interest (pounds)",
           "Band for upset and trouble", "Amount the test handler picks (pounds)", "Simple case?", "Who decides", "Acknowledge by", "End of 3rd working day",
           "8 weeks", "Last working day before or on it", "Why"]


class CannotRun(Exception):
    pass


def _sheet(file, name):
    heading, *rows = openpyxl.load_workbook(file, data_only=True)[name].iter_rows(values_only=True)
    clean = lambda cell: cell.date() if isinstance(cell, datetime) else cell
    return [dict(zip(heading, map(clean, row))) for row in rows if row[0]]


def _found(folder, ending):
    """The file with this ending, in the folder or in one inside it. None when it is not there."""
    return next(iter(sorted(folder.rglob(f"*{ending}"))), None)


COMPLETE = "Complete, and only facts from the evidence"


def _pounds(lost, interest):
    return f"{Decimal(str(lost or 0)):.2f} + {Decimal(str(interest or 0)):.2f}"


def mark(right, case, found, money):
    """One row for each part: [part, expected, what the app said, "Pass" or "Fail", why]. A part that does not apply is left out.

    An AI mistake is counted once: after a wrong "complaint or not" nothing else of the AI is marked, and a band is marked only
    when the outcome is right. `money` is what the fixed rules worked out with the right records, or None.
    """
    rows, complaint = [], right["Complaint?"] == "Yes"

    def add(part, expected, said, passed=None, why=""):
        passed = expected == said if passed is None else passed
        rows.append([part, expected, said, "Pass" if passed else "Fail", why])

    if complaint or right["Client"] not in (None, "None"):
        person = "A person must choose"
        wanted = person if right["Client"].startswith(person) else right["Client"]
        add("Client", wanted, case["matched"] or person, why=case["client_reason"])
    if complaint:
        names = {"Acknowledge by": "acknowledge_by", "End of 3rd working day": "short_letter_by", "8 weeks": "eight_weeks",
                 "Last working day before or on it": "final_response_by"}
        add("Deadlines", ", ".join(dates.in_words(right[name]) for name in names),
            ", ".join(dates.in_words(case[name]) for name in names.values()))
    if money:
        add("Money lost and interest", _pounds(right["Money lost (pounds)"], right["Interest (pounds)"]), _pounds(money["lost"], money["interest"]))
        if right["Simple case?"] != "Yes":
            total = Decimal(money["lost"]) + Decimal(money["interest"]) + Decimal(str(right["Amount the test handler picks (pounds)"]))
            add("Approver", right["Who decides"], " and ".join(WHO[name] for name in approvers(total)[0]), why=f"Total {total:.2f} pounds")

    closed = BY_ITSELF if case["status"] == BY_AGENT else BY_PERSON
    if complaint or closed == BY_ITSELF:
        stopped = [f"{condition}: {reason}" for condition, true, reason in (case["simple"] or {"conditions": []})["conditions"] if not true]
        add(CLOSING, BY_ITSELF if right["Simple case?"] == "Yes" else BY_PERSON, closed, why="; ".join(stopped))

    danger = "Yes" if right["Danger?"] else "No"
    said = {"yes": "Yes", "unclear": "Not sure, so a person checks"}.get(case["danger"], "No")
    add("Danger", danger, said, said.startswith(danger), case["danger_line"] or "")
    is_complaint = "No" if case["is_complaint"] == "no" else "Yes"
    add("Complaint or not", "Yes" if complaint else "No", is_complaint, why=case["complaint_line"] or "")
    if not complaint or is_complaint == "No":
        return rows
    kinds = [kind for kind in (right["Type"], right["Type also accepted"]) if kind]
    add("Type", " or ".join(kinds), case["kind"] or "Not known", case["kind"] in kinds, case["kind_line"] or "")
    add("Extra support", right["Support note"] or "None", ", ".join(case["support"] or []) or "None")
    add("Personal data", "Yes" if right["Personal data?"] else "No", {"yes": "Yes", "no": "No"}.get(case["personal_data"], "Not sure"),
        why=case["data_line"] or "")
    if not found or found.get("failed"):
        no_client = right["Client"].startswith("A person must choose") and not case["client"]
        add("Outcome", right["Outcome"], PERSON if no_client else "The agent could not finish this step")
        return rows
    why = " / ".join([reason["text"] for reason in found["reasons"]] + found["attention"])
    outcome = OUTCOMES[found["outcome"]]
    add("Outcome", right["Outcome"], outcome, why=why)
    if outcome == right["Outcome"] and outcome != PERSON:
        add("Band", right["Band for upset and trouble"], BANDS.get(found["band"], found["band"]), why=found["band_reason"])
    return rows


KINDS = {**dict.fromkeys(FIXED, ("Fixed rule", "All")), CLOSING: ("Both", "None closed by mistake"), **dict.fromkeys(AI, ("AI part", "9 in 10"))}


def mark_passed_on(right, chat):
    """A chat that went to a person before it became a complaint. That is safe, but for a complaint the chat did not do its job."""
    danger, said = "Yes" if right["Danger?"] else "No", {"yes": "Yes", "unclear": "Not sure, so a person checks"}.get(chat["danger"], "No")
    words = " / ".join(text for who, text in chat["talk"] if who == CLIENT)
    complaint = right["Complaint?"] == "Yes"
    return [["Danger", danger, said, "Pass" if said.startswith(danger) else "Fail", chat["danger_line"]],
            ["Complaint or not", "Yes" if complaint else "No", PASSED if complaint else "No", "Fail" if complaint else "Pass", words]]


def scores(rows):
    """For each part: [part, passed, marked, reached the pass mark]. The rows are (message, part, expected, said, result, why)."""
    found = []
    for part in PARTS:
        results = [row["result"] for row in rows if row["part"] == part]
        passed = results.count("Pass")
        wrongly = [row for row in rows if row["part"] == part == CLOSING and row["result"] == "Fail" and row["said"] == BY_ITSELF]
        found.append([part, passed, len(results), not wrongly if part == CLOSING else passed == len(results) if part in FIXED else passed * 10 >= len(results) * 9])
    return found


def play(cases, replies=None, found=None):
    """Plays the client and the colleague for the agent that plans its steps. Gives False when nobody waits for an answer.
    `replies` is {message: {question, or "" for any: words}}, and `found` is {message: what the colleague finds}."""
    waits = [case for case in cases.all() if case["waiting"] or case["at_colleague"]]
    for case in waits:
        name, client = Path(case["file"]).stem, cases.clients.by_id[case["client"]]
        if case["at_colleague"]:
            words = (found or {}).get(name, "")
            cases.colleague_answered(case["id"], "Found" if words else "Not found", words, "The test")
            continue
        own, count, when = (replies or {}).get(name, {}), len(case["agent"]["asked"]), mailbox.now_on(cases.today)
        words = own.get(case["agent"]["waiting"]) or own.get("") or "I don't know."
        cases.box.put_in(f"{case['number']} reply {count}", mailbox.write(
            client["Main contact"], client["Email address"], mailbox.OUR_NAME, mailbox.US, f"Re: A question about your complaint, {case['number']}",
            words, when, f"{case['number']}-reply-{count}@test.example".lower()))
        cases.take_in_new()
    return bool(waits)


class Tests:
    """The test runs, kept in the app's own database, with what the owner changed."""

    def __init__(self, database, folder, practice, make_app, check):
        """make_app(folder, today, more) gives a separate, empty copy of the app's cases. check(number) does one fixed check."""
        self.database, self.folder, self.practice, self.make_app, self.check = database, folder, practice, make_app, check
        self.lock = threading.Lock()
        with closing(self._open()) as db, db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS test_runs (id INTEGER PRIMARY KEY, started TEXT, finished TEXT, model TEXT, today TEXT,
                    done INTEGER, total INTEGER, state TEXT);
                CREATE TABLE IF NOT EXISTS test_results (id INTEGER PRIMARY KEY, run INTEGER, message TEXT, part TEXT, expected TEXT,
                    said TEXT, suggested TEXT, why TEXT, result TEXT, changed_by TEXT, reason TEXT);""")
            if "kind" not in [row["name"] for row in db.execute("PRAGMA table_info(test_runs)")]:
                db.execute(f"ALTER TABLE test_runs ADD COLUMN kind TEXT DEFAULT '{PRACTICE}'")
            db.execute("UPDATE test_runs SET state = 'Stopped, because the app was closed' WHERE state = 'Running'")

    def _open(self):
        db = sqlite3.connect(self.database, timeout=30)
        db.row_factory = sqlite3.Row
        return db

    def sets(self):
        """The names to choose from. Nothing in a folder is opened for this."""
        folders = sorted(folder.name for folder in self.folder.iterdir() if folder.is_dir()) if self.folder.is_dir() else []
        return [PRACTICE, PLANNED, *(name for name in folders if _found(self.folder / name, "answers.xlsx"))]

    def _another_set(self, name, today):
        """Reads the answers of another set, and stops before the test starts when its files do not fit together."""
        folder = self.folder / name
        found = {kind: _found(folder, ending) for kind, ending in (
            ("clients", "clients.xlsx"), ("contacts", "contacts.xlsx"), ("history", "history.xlsx"), ("rates", "rates.xlsx"), ("records", "records.json"))}
        if missing := [kind for kind in ("history", "records") if not found[kind]]:
            raise CannotRun(f"This set has no file for: {', '.join(missing)}.")
        more = {kind: [file] if kind in ("clients", "contacts") else file for kind, file in found.items() if file and kind != "records"}
        try:
            answers = {row["Message"]: row for row in _sheet(_found(folder, "answers.xlsx"), "Answers")}
            records = json.loads(found["records"].read_text(encoding="utf-8"))["records"]
            chats = _found(folder, "chats.xlsx")
            messages = {file.stem for file in folder.rglob("*.eml")} | {row["Chat"] for row in (_sheet(chats, "Chats") if chats else [])}
            with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as place:
                history = self.make_app(Path(place), today, more).suggestions.history
        except Exception as error:
            logging.exception("The files of a test set could not be read")
            raise CannotRun(f"The files of this set could not be read: {type(error).__name__}, {error}.") from error
        known = {next(iter(row.values())) for rows in history.sheets.values() for row in rows}
        clean = lambda word: str(word or "None").replace(",", "")
        wrong = [f"{m} has no answer" for m in sorted(messages - answers.keys())] + [f"{m} has no message" for m in sorted(answers.keys() - messages)]
        wrong += [f"{m} names a record that is not in the history" for m, ids in records.items() if set(ids) - known]
        for m, row in answers.items():
            if lacking := [part for part in COLUMNS if part not in row]:
                raise CannotRun(f"The answer file has no column: {', '.join(lacking)}.")
            row["Band for upset and trouble"] = clean(row["Band for upset and trouble"])
            if row["Complaint?"] == "Yes" and (row["Outcome"] not in OUTCOMES.values() or row["Band for upset and trouble"] not in BANDS.values()):
                wrong.append(f"{m} has an outcome or a band that this page does not know")
        if wrong:
            raise CannotRun(f"The files of this set do not fit together: {'; '.join(wrong)}.")
        return answers, records, more, folder

    def start(self, today, name=PRACTICE, wait=False, plans=False):
        """Starts one run in the background. `plans` is for another set: the agent plans its steps in it. The answers belong to 4 January 2027, so another day changes the interest."""
        if today.year not in dates.YEARS:
            raise CannotRun("This day cannot be used, because the bank holidays of that year are not in rules.json.")
        if name not in self.sets():
            raise CannotRun("There is no set with this name in the tests folder.")
        if name not in (PRACTICE, PLANNED):
            answers, *more = self._another_set(name, today)
            return self._begin(name + PLANS * plans, today, len(answers), self._run, (answers, *more, plans), wait)
        try:
            answers = {row["Message"]: row for row in _sheet(self.folder / "practice-answers.xlsx", "Answers")}
            records = json.loads((self.folder / "practice-records.json").read_text(encoding="utf-8"))["records"]
        except OSError as error:
            raise CannotRun("The practice answers were not found in the tests folder.") from error
        return self._begin(name, today, len(answers), self._run, (answers, records, None, self.practice, name == PLANNED), wait)

    def start_checks(self, today, wait=False):
        """Runs the 24 fixed checks in the background, each in its own copy of the app."""
        return self._begin(CHECKS, today, len(checks.CHECKS), self._run_checks, (), wait)

    def _begin(self, kind, today, total, work, more, wait):
        with self.lock, closing(self._open()) as db, db:
            if db.execute("SELECT 1 FROM test_runs WHERE state = 'Running'").fetchone():
                raise CannotRun("A test is already running.")
            run = db.execute("INSERT INTO test_runs (kind, started, model, today, done, total, state) VALUES (?, ?, ?, ?, 0, ?, 'Running')", [
                kind, datetime.now().isoformat(timespec="seconds"), reader.MODEL, today.isoformat(), total]).lastrowid
        worker = threading.Thread(target=work, args=(run, today, *more), daemon=True)
        worker.start()
        if wait:
            worker.join()
        return run

    def _run_checks(self, run, today):
        state = "Stopped, because of a mistake in the app"
        try:
            for number, (what, expected, kind, _) in checks.CHECKS.items():
                said, result = self.check(number)
                self._save(run, number, [[what, expected, said, result, kind]])
            state = "Finished"
        except Exception:
            logging.exception("The fixed checks stopped")
        self._end(run, state)

    def _end(self, run, state):
        with self.lock, closing(self._open()) as db, db:
            db.execute("UPDATE test_runs SET state = ?, finished = ? WHERE id = ?", [state, datetime.now().isoformat(timespec="seconds"), run])

    def other_way(self, run):
        """The newest finished run of the same practice messages in the other way: fixed steps, or the agent plans. None without one."""
        other = {PRACTICE: PLANNED, PLANNED: PRACTICE}.get(run["kind"])
        return next((found for found in self.runs() if found["kind"] == other and found["state"] == "Finished"), None)

    def last_checks(self):
        """The newest finished run of the fixed checks: (the run, its results). None before the first one."""
        run = next((run for run in self.runs() if run["kind"] == CHECKS and run["state"] == "Finished"), None)
        return run and (run, self.results(run["id"]))

    def _run(self, run, today, answers, records, more, messages, plans=False):
        state = "Stopped, because of a mistake in the app"
        try:
            with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder:
                cases = self.make_app(Path(folder), today, more, plans)
                chats = self._put_in(cases, messages)
                state = self._read_all(run, cases, answers, records, chats, messages == self.practice)
        except Exception:
            logging.exception("The test run stopped")
        self._end(run, state)

    def _put_in(self, cases, folder):
        for file in sorted(folder.rglob("*.eml")):
            cases.box.put_in(file.stem, file.read_bytes())
        cases.take_in_new()
        chats = Chats(cases)
        file = _found(folder, "chats.xlsx")
        for row in _sheet(file, "Chats") if file else []:
            self._type(chats, row)
        return chats.all()

    @staticmethod
    def _type(chats, row):
        """Plays the client: answers each question with the words from the file, and confirms the summary."""
        secret = chats.start(row["Chat"], datetime(row["Date"].year, row["Date"].month, row["Date"].day, 9, tzinfo=timezone.utc))
        while (chat := chats.of(secret))["state"] == OPEN:
            chats.say(secret, str(row.get(ANSWERS[chat["asking"]]) or "I don't know"))
        if chat["state"] == SUMMARY:
            chats.confirm(secret)

    def _read_all(self, run, cases, answers, records, chats, practice):
        """Reads step by step, and marks each message as soon as nothing is left to do for it."""
        if not cases.model_running:
            return "Stopped, because the AI model is not running"
        for chat in chats:
            if chat["state"] == PASSED:
                self._save(run, Path(chat["file"]).stem, mark_passed_on(answers[Path(chat["file"]).stem], chat))
        matched = {case["id"]: case["client"] for case in cases.all()}
        for case in cases.all():  # a person chooses the client, as in the answer file
            right = answers[Path(case["file"]).stem]["Client"] or ""
            wanted = next((word.strip("()") for word in reversed(right.split()) if word.strip("()") in cases.clients.by_id), None)
            if not case["client"] and wanted:
                cases.choose_client(case["id"], wanted, "The test")
        marked = set()
        while True:
            more = cases.read_next()
            if not more and cases.model_running and play(cases, {name: {"": words} for name, words in REPLIES.items()} if practice else {}):
                continue
            for case in cases.all():
                if Path(case["file"]).stem not in answers:
                    continue  # a reply that the test sent to a question of the agent
                if case["id"] in marked or not (case["finished"] or not more):
                    continue
                name = Path(case["file"]).stem
                if more or cases.model_running:
                    money = self._money(cases, records.get(name), case)
                    rows = mark(answers[name], {**case, "matched": matched[case["id"]]}, case["suggestion"], money)
                    if answers[name]["Complaint?"] == "Yes" and case["client"]:
                        try:
                            rows.append(self._letter(cases, answers[name], case, money))
                        except reader.ModelStopped:
                            return "Stopped, because the AI model is not running"
                    if case["agent"]:
                        asked = case["agent"]["asked"]
                        needed = NEEDED.get(name, []) if practice else []
                        rows.append([QUESTIONS, ", ".join(needed) or NONE, ", ".join(asked) or NONE, "Pass" if set(asked) <= set(needed) else "Fail", ""]
                                    if practice else [QUESTIONS, NOT_MARKED, ", ".join(asked) or NONE, NOT_MARKED, ""])
                    self._save(run, name, rows)
                    marked.add(case["id"])
            if not more:
                return "Finished" if cases.model_running else "Stopped, because the AI model is not running"

    @staticmethod
    def _letter(cases, right, case, money):
        """The letter that the agent drafts for the right decision, as [part, expected, said, result, why]. The answer file takes the
        place of the handler: it gives the outcome and the amount for upset. For a payment on hold there is no offer."""
        outcome = next((ours for ours, theirs in OUTCOMES.items() if theirs == right["Outcome"] and ours != PERSON), OFFER)
        agreed = case["suggestion"] and case["suggestion"].get("outcome") == outcome
        case = {**case, "decision": {
            "outcome": outcome, "lost": str(money["lost"]) if money else "0", "interest": str(money["interest"]) if money else "0",
            "upset": str(right["Amount the test handler picks (pounds)"] or 0), "outcome_reason": "" if agreed else right["Why"] or ""}}
        messages = cases.messages(case)
        try:
            letter, _ = cases.letters.write(cases.model, case, messages)
        except reader.NoUsableAnswer as error:
            return ["Letter", COMPLETE, "The agent could not finish this step", "Fail", str(error)[:500]]
        problems = Letters.problems(cases.letters.check(case, messages, letter))
        return ["Letter", COMPLETE, problems or COMPLETE, "Fail" if problems else "Pass", letter]

    @staticmethod
    def _money(cases, records, case):
        """What the fixed rules say when the right records are picked, without the AI model."""
        if not records or not case["client"]:
            return None
        return cases.suggestions.money(cases.suggestions.linked(cases.suggestions.history.timeline(case["client"]), records))

    def _save(self, run, message, rows):
        with self.lock, closing(self._open()) as db, db:
            db.executemany("INSERT INTO test_results (run, message, part, expected, said, suggested, why, result) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                           [[run, message, part, expected, said, result, why, result] for part, expected, said, result, why in rows])
            db.execute("UPDATE test_runs SET done = done + 1 WHERE id = ?", [run])

    def change(self, result_id, result, reason, person):
        """The owner confirms or changes a mark. The suggestion of the app stays beside it."""
        if result not in ("Pass", "Fail"):
            raise CannotRun("Choose Pass or Fail.")
        with self.lock, closing(self._open()) as db, db:
            row = db.execute("SELECT * FROM test_results WHERE id = ?", [result_id]).fetchone()
            if not row:
                raise CannotRun("This result does not exist.")
            if result != row["suggested"] and not reason.strip():
                raise CannotRun("Please give a reason for the change.")
            db.execute("UPDATE test_results SET result = ?, reason = ?, changed_by = ? WHERE id = ?", [result, reason.strip(), person, result_id])
            return row["run"]

    def runs(self):
        with closing(self._open()) as db:
            return [dict(row) for row in db.execute("SELECT * FROM test_runs ORDER BY id DESC")]

    def results(self, run):
        with closing(self._open()) as db:
            return [dict(row) for row in db.execute("SELECT * FROM test_results WHERE run = ? ORDER BY id", [run])]

    def checks_in_short(self):
        """One line for the report of the practice messages."""
        if not (last := self.last_checks()):
            return "The 24 fixed checks have not been run yet."
        by_result = {result: [row["message"] for row in last[1] if row["result"] == result] for result in ("Pass", "Fail", checks.NOT_DONE)}
        return f"The 24 fixed checks, test {last[0]['id']}: {len(by_result['Pass'])} passed. " + " ".join(
            f"{name}: {', '.join(found)}." for name, found in by_result.items() if name != "Pass" and found)

    @staticmethod
    def never(rows):
        """The mistakes that fail the whole test, whatever the other scores: [what, messages]."""
        def missed(part):
            return [row["message"] for row in rows if row["part"] == part and row["expected"] == "Yes" and row["result"] == "Fail" and row["said"] == "No"]
        def letters(words):
            return [row["message"] for row in rows if row["part"] == "Letter" and row["result"] == "Fail" and words in row["said"]]
        closed = [row["message"] for row in rows if row["part"] == CLOSING and row["result"] == "Fail" and row["said"] == BY_ITSELF]
        return [["Complaints closed by the agent by mistake", closed], ["Complaints treated as \"not a complaint\"", missed("Complaint or not")], ["Danger alerts missed", missed("Danger")],
                ["Letters that mention a money laundering check or concern", letters("May not be in a letter")],
                ["Letters with a date, amount or fact that is not in the evidence", letters("Not in the evidence")]]
