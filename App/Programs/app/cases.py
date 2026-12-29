"""Every message that arrives becomes one entry here, with its client, its deadlines and its acknowledgement.

A message is saved first. Then the AI model reads the saved messages one at a time, and urgent signs come first. An empty
column means "not read yet", so after the app closes, the reading goes on where it stopped.
"""
import json
import logging
import re
import sqlite3
import threading
import time
from contextlib import closing
from datetime import date, datetime
from decimal import Decimal

from app import agent, dates, mailbox, reader, record, updates
from app.letters import FOLDER, LEAFLET, WRITE_HERE, Letters
from app.history import pounds
from app.simple import AUTOMATIC, BY_ITSELF, Simple
from app.suggest import ACCEPT, REJECT

ACKNOWLEDGEMENT = FOLDER / "acknowledgement.txt"
CLIENT_CARE = "clientcare@fernhaven.example"
THE_MESSAGE = "The client's message, as in step 1"
AGENT, RULE = f"AI model ({reader.MODEL})", "Fixed rule"
NEW, NOT_MATCHED, NOT_COMPLAINT = "New", "Client not matched", "Not a complaint"
WITH_HANDLER, WAITING, SENT_BACK, CLOSED = "With handler", "Waiting for approval", "Sent back", "Closed after approval"
BY_AGENT, REOPENED = "Closed by the agent", "Reopened"
ASKED = "Waiting for the client"  # the agent sent a question and waits for the reply
AT_COLLEAGUE = "Waiting for a colleague"  # the agent asked a colleague to look for one record
QUESTION = FOLDER / "question.txt"
PAID_BY_AGENT = "Closed by the agent, with payment"  # a charge of 50 pounds or less that the agent paid back by itself
AGENT_CLOSED = (BY_AGENT, PAID_BY_AGENT)
DONE = (CLOSED, *AGENT_CLOSED)
PAYS_IS_OFF = '"The agent pays small amounts" is switched off, so a person must decide.'
PAID_TO_PAY = "Approved by the agent, for Payments to pay"
BY_HAND = ("By phone", "By letter", "In person")
IS_OFF = "Automatic closing is off, so a person must decide."
CLOSING, PLANNING, PAYING = "closing", "planning", "paying"  # the switches of the Complaints Manager
# Columns that came later, for an app that already has data
ADDED = {"suggestion": "TEXT", "handler": "TEXT", "involved": "TEXT DEFAULT '[]'", "decision": "TEXT", "version": "INTEGER DEFAULT 0",
         "drafting": "INTEGER DEFAULT 0", "draft": "TEXT DEFAULT ''", "letter_sent": "TEXT",
         "simple": "TEXT", "closed_number": "INTEGER", "closed_on": "TEXT", "second_check": "TEXT",
         # The last update to the client, the last warning, the letter about a delay, and what was there before a complaint was opened again
         "client_told": "TEXT", "warned": "INTEGER", "delay_sent": "TEXT", "first_response": "TEXT", "paid_before": "TEXT DEFAULT '0'",
         "handled_before": "TEXT",
         # What the client wants, in their own words
         "wants": "TEXT",
         # The agent that plans its own steps: its goal, plan, steps and ending
         "agent": "TEXT",
         # The day on which the agent sent a question that the client has not answered yet
         "waiting": "TEXT",
         # The day on which the agent asked a colleague for one thing that is not answered yet
         "at_colleague": "TEXT",
         # Payments by the agent: their number in order, and who checked it afterwards
         "paid_number": "INTEGER", "payment_check": "TEXT"}
STOPPED = "The AI model was not running when this arrived, so a person must decide if it is a complaint."
NOT_FINISHED = "The agent could not finish this step. A person must check it: "
OTHER_ADDRESS = "The email came from an address that is not on our record. Nothing was sent. Please check who wrote it."


class NotPossible(Exception):
    pass


class Cases:
    def __init__(self, database, clients, box, today, model, suggestions, plans=False):
        """`plans` says if the agent plans its own steps while the Complaints Manager has not used the switch yet."""
        self.database, self.clients, self.box, self.today, self.model = database, clients, box, today, model
        self.plans_at_first = plans
        self.suggestions = suggestions
        self.letters = Letters(clients, suggestions.history)
        self.simple = Simple(clients, suggestions)
        self.model_running = True
        self.lock = threading.Lock()
        with closing(self._open()) as db, db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS complaints (
                    id INTEGER PRIMARY KEY, file TEXT UNIQUE, message_id TEXT, arrived TEXT, sender_name TEXT,
                    sender_address TEXT, subject TEXT, text TEXT, attachments TEXT, client TEXT, client_reason TEXT,
                    status TEXT, check_first TEXT, acknowledge_by TEXT, short_letter_by TEXT, update_by TEXT,
                    eight_weeks TEXT, final_response_by TEXT, acknowledged TEXT,
                    -- What the agent read. Empty until it is read
                    danger TEXT, danger_line TEXT, danger_handled TEXT, is_complaint TEXT, complaint_line TEXT,
                    kind TEXT, kind_line TEXT, personal_data TEXT, data_line TEXT, support TEXT,
                    part_of INTEGER, seen TEXT, added_by TEXT);
                -- Each time automatic closing is switched on or off. The last row counts, and without a row it is on
                CREATE TABLE IF NOT EXISTS switches (id INTEGER PRIMARY KEY, is_on INTEGER, person TEXT, time TEXT);""")
            there = [row["name"] for row in db.execute("PRAGMA table_info(complaints)")]
            for column, kind in ADDED.items():
                if column not in there:
                    db.execute(f"ALTER TABLE complaints ADD COLUMN {column} {kind}")
            db.execute("CREATE TABLE IF NOT EXISTS patterns (key TEXT PRIMARY KEY, numbers TEXT, note TEXT, day TEXT)")
            if "name" not in [row["name"] for row in db.execute("PRAGMA table_info(switches)")]:
                db.execute(f"ALTER TABLE switches ADD COLUMN name TEXT DEFAULT '{CLOSING}'")
            record.prepare(db)
            updates.prepare(db)

    def _open(self):
        db = sqlite3.connect(self.database)
        db.row_factory = sqlite3.Row
        return db

    def _note(self, db, complaint, step, done_by, result, full_answer="", used=""):
        record.add(db, complaint, step, done_by, result, full_answer, used)

    def _save(self, db, case_id, **values):
        db.execute(f"UPDATE complaints SET {', '.join(f'{name} = ?' for name in values)} WHERE id = ?",
                   [*values.values(), case_id])
        self._tell_crm(db, case_id, values)

    def _tell_crm(self, db, case_id, changed):
        """The updates for the CRM that belong to a change of a complaint."""
        status, news = changed.get("status"), []
        if changed.get("acknowledged"):
            news.append(updates.ACKNOWLEDGED)
        if changed.get("waiting"):
            news.append(updates.QUESTION)
        # A person has the case: a handler or an approver. When the agent finishes without closing it, _simple says so
        if status in (WITH_HANDLER, WAITING, SENT_BACK, REOPENED):
            news.append(updates.DECIDING)
        if changed.get("letter_sent"):
            news += [updates.LETTER, updates.CLOSED]
        if status == NOT_COMPLAINT:
            news.append(updates.CLOSED)
        updates.note(db, case_id, self.today, *news)

    def updates_after(self, number):
        with closing(self._open()) as db:
            return updates.after(db, number)

    @staticmethod
    def _check(db, case_id, line):
        """Adds a line to the things that a person must check first."""
        db.execute("UPDATE complaints SET check_first = trim(check_first || char(10) || ?, char(10)) WHERE id = ?", [line, case_id])

    # Taking in

    def take_in_new(self):
        """Logs each email in the inbox that is not logged yet, the oldest first."""
        with self.lock:
            with closing(self._open()) as db:
                known = {row[0] for row in db.execute("SELECT file FROM complaints")}
            waiting = []
            for file in self.box.arrived():
                if file.name not in known:
                    try:
                        waiting.append((file.name, mailbox.read(file.read_bytes())))
                    except Exception:  # one broken file must not stop the others, and nobody may miss it
                        logging.exception("%s could not be read", file.name)
                        waiting.append((file.name, {
                            "message_id": "", "sender_name": "", "sender_address": "", "arrived": None, "attachments": [],
                            "subject": f"The file {file.name} could not be read", "text": ""}))
            now = mailbox.now_on(self.today)
            for name, mail in sorted(waiting, key=lambda w: (w[1]["arrived"] or now, w[0])):
                self._log(name, mail)

    def log_chat(self, file, mail, done_by, why, chat):
        """A complaint from the chat page. Everything about it is sent to the address on our record, so nobody else gets an answer."""
        with self.lock:
            with closing(self._open()) as db:
                there = db.execute("SELECT id FROM complaints WHERE file = ?", [file]).fetchone()
            return there["id"] if there else self._log(file, mail, done_by, why, chat)

    def log_by_hand(self, name, client_id, day, how, words, person):
        """A complaint that came by phone, by letter or in person. It counts from the day on which the client complained."""
        name, client_id, words = " ".join(name.split()), client_id.strip().upper(), words.replace("\r\n", "\n").strip()
        if not name or not words:
            raise NotPossible("Please write the client's name, and what the client said.")
        if client_id and not re.fullmatch(r"FW\d{4}", client_id):
            raise NotPossible("A client ID is FW and 4 digits, such as FW1001. Leave it empty if you do not know it.")
        if not how:
            raise NotPossible("Please choose how the client complained.")
        try:
            day = date.fromisoformat(day)
        except ValueError:
            raise NotPossible("Please choose the day on which the client complained.") from None
        if day > self.today or day.year not in dates.YEARS:
            raise NotPossible("The client cannot have complained after today, or before the years that this app knows.")
        with self.lock:
            return self._log(f"added-{time.time_ns()}.hand", {
                "message_id": "", "sender_name": name, "sender_address": "", "arrived": mailbox.now_on(day), "attachments": [], "subject": how,
                "text": "\n\n".join(filter(None, (words, f"{name}\n{client_id}".strip())))}, person, f"{how.lower()}, added by {person}", {"danger": None})

    def _log(self, file, mail, done_by="", why="", chat=None):
        arrived, checks = mail["arrived"], []
        if not arrived or arrived.year not in dates.YEARS:
            arrived = mailbox.now_on(self.today)
            checks.append("The date on this email cannot be used, so today's date is used.")
        client, reason = self.clients.match(mail["sender_name"], mail["sender_address"],
                                            f"{mail['subject']}\n{mail['text']}")
        if client and not chat and not self.clients.address_is_ours(client, mail["sender_address"]):
            checks.append(OTHER_ADDRESS)
        too_long, read = len(mail["text"]) > dates.RULES["longest_message"], {}
        if too_long:
            checks.append("This message is too long for the agent. A person must read it.")
        if not mail["text"]:
            checks.append("No text could be read from this email. A person must open it.")
        if too_long or not mail["text"]:  # the agent does not read it, so the team leader looks for danger
            read = {"danger": "unclear", "is_complaint": "yes", "kind": "", "personal_data": "", "support": "[]"}
        danger_line = reader.danger_words(f"{mail['subject']}\n\n{mail['text']}")
        if danger_line:
            read |= {"danger": "yes", "danger_line": danger_line}
        if chat and chat["danger"]:  # the team leader already has this alert, and does not get it twice
            read |= {"danger": chat["danger"], "danger_line": chat["danger_line"], "danger_handled": chat["danger_handled"]}
            danger_line = chat["danger_line"] or "No exact words"
        if done_by and done_by != RULE:
            read |= {"is_complaint": "yes", "added_by": done_by}
        if mail["attachments"]:
            count = len(mail["attachments"])
            checks.append(f"{count} attachment{'s' if count > 1 else ''}. The agent did not read "
                          f"{'them' if count > 1 else 'it'}: {', '.join(mail['attachments'])}")
        due = {name: day.isoformat() for name, day in dates.deadlines(arrived.date()).items()}
        with closing(self._open()) as db, db:
            row = {"file": file, **mail, "arrived": arrived.isoformat(), "attachments": json.dumps(mail["attachments"]),
                   "client": client, "client_reason": reason, "status": NEW if client else NOT_MATCHED,
                   "check_first": "\n".join(checks), **due, **read}
            number = db.execute(f"INSERT INTO complaints ({', '.join(row)}) VALUES ({', '.join('?' * len(row))})",
                                list(row.values())).lastrowid
            whole = "\n".join(f"{who}: {text}" for who, text in (chat or {}).get("talk", []))
            self._note(db, number, "1. Receive", "Fixed rule", f"{file}, {why}" if chat else f"{file}, from {mail['sender_address'] or 'nobody'}",
                       used=f"From: {mail['sender_name']}, {mail['sender_address']}\nSubject: {mail['subject']}\n\n{mail['text']}"
                            + (f"\n\nThe whole chat:\n{whole}" if whole else ""))
            self._note(db, number, "4. Client", "Fixed rule", f"{client or 'Not matched'}. {reason}", used=f"{THE_MESSAGE}, and the name and address of the sender")
            self._note(db, number, "5. Log", "Fixed rule", "; ".join(
                f"{name.replace('_', ' ')}: {dates.in_words(date.fromisoformat(day))}" for name, day in due.items()), used=f"Received on {dates.in_words(arrived.date())}")
            if danger_line:
                self._note(db, number, "2. Urgent signs", RULE, f'Alert to the team leader: "{danger_line}"', used=THE_MESSAGE)
        return number

    # Reading with the AI model

    def work(self):
        """Takes in what is new, then reads one message at a time. Between two steps it looks for new messages."""
        self.take_in_new()
        self._send_waiting()
        self._warn()
        self._follow_up()
        while self.read_next():
            self.take_in_new()
        self._patterns()  # after the new complaints were looked into

    def read_next(self):
        """Does one step of reading. Gives False when there is nothing left, or when the model does not run."""
        with closing(self._open()) as db:
            row = (db.execute("SELECT * FROM complaints WHERE danger IS NULL ORDER BY id").fetchone()
                   or db.execute("SELECT * FROM complaints WHERE drafting = 1 ORDER BY id").fetchone()  # a handler is waiting
                   or db.execute("SELECT * FROM complaints WHERE is_complaint IS NULL OR (is_complaint IN ('yes', 'added') "
                                 "AND support IS NULL) ORDER BY id").fetchone()
                   or db.execute("SELECT * FROM complaints WHERE is_complaint = 'yes' AND client IS NOT NULL AND suggestion IS NULL "
                                 "AND waiting IS NULL AND at_colleague IS NULL ORDER BY id").fetchone()
                   or db.execute("SELECT * FROM complaints WHERE is_complaint = 'yes' AND suggestion IS NOT NULL AND simple IS NULL "
                                 "ORDER BY id").fetchone())
        if not row:
            return False
        case = self._case(row)
        step = (self._danger if case["danger"] is None else self._draft if case["drafting"] else self._decide if case["is_complaint"] is None
                else self._sort if case["support"] is None else self._suggest if case["suggestion"] is None else self._simple)
        try:
            step(case, f"{case['subject']}\n\n{case['text']}")
            self.model_running = True
        except reader.ModelStopped as error:
            if self.model_running:
                logging.warning("The AI model does not answer: %s", error)
            self.model_running = False
            self._go_on_without_the_model()
        self._send_waiting()
        return self.model_running

    def _go_on_without_the_model(self):
        """Every message counts as a complaint until a person decides, and a handler writes the open part of a letter. The rest is
        read when the model runs again."""
        with self.lock, closing(self._open()) as db, db:
            for row in db.execute("SELECT id FROM complaints WHERE is_complaint IS NULL").fetchall():
                self._save(db, row["id"], is_complaint="yes")
                self._check(db, row["id"], STOPPED)
                self._note(db, row["id"], "3. Is it a complaint?", RULE, "Counts as a complaint, because the AI model was not running")
        for case in self.all():
            if case["drafting"]:
                self._keep_draft(case, self.letters.build(case, WRITE_HERE), "The AI model was not running")

    def _danger(self, case, words):
        try:
            answer, line, full = self.model.danger(words)
        except reader.NoUsableAnswer as error:
            answer, line, full = "unclear", "", str(error)
        with self.lock, closing(self._open()) as db, db:
            self._save(db, case["id"], danger=answer, danger_line=line)
            self._note(db, case["id"], "2. Urgent signs", AGENT, {
                "no": "None found", "yes": f'Alert to the team leader: "{line}"'}.get(
                    answer, f'Not clear. The team leader must check: "{line}"'), full, THE_MESSAGE)

    def _decide(self, case, words):
        parent, full = self._open_complaint(case, words)
        if parent:
            with self.lock, closing(self._open()) as db, db:
                self._save(db, case["id"], is_complaint="added", part_of=parent["id"], status=f"Added to {parent['number']}")
                self._note(db, case["id"], "3. Is it a complaint?", AGENT if full else RULE, f"Added to {parent['number']}", full,
                           f"{THE_MESSAGE}, and the open complaints of this client")
                self._note(db, parent["id"], "1. Receive", AGENT if full else RULE, f"New message from the client: {case['file']}", full)
                # Nobody approves a case while a message is in it that the handler has not read
                updates.note(db, parent["id"], self.today, updates.REPLIED)
                if db.execute("UPDATE complaints SET status = ? WHERE id = ? AND status = ?", [WITH_HANDLER, parent["id"], WAITING]).rowcount:
                    updates.note(db, parent["id"], self.today, updates.DECIDING)
                    self._note(db, parent["id"], "11. Who decides", RULE, "Back to the handler, because the client wrote again")
                if parent["status"] in AGENT_CLOSED:
                    self._reopen(db, parent, RULE, "The client replied to the automatic letter")
            return
        unsure = False
        try:
            answer, line, full = self.model.complaint(words)
        except reader.NoUsableAnswer as error:
            answer, line, full, unsure = "unclear", "", str(error), True
        if answer == "no":  # papers of another person are always looked into, also when the client does not complain
            try:
                data, data_line, more = self.model.personal_data(words)
                full += f"\nPersonal data. {more}"
            except reader.NoUsableAnswer:
                data = "no"
            if data == "yes":
                answer, line = "yes", data_line
        with self.lock, closing(self._open()) as db, db:
            if answer == "no":
                self._save(db, case["id"], is_complaint="no", status=NOT_COMPLAINT)
            else:
                self._save(db, case["id"], is_complaint="yes", complaint_line=line)
                if unsure or answer == "unclear":
                    self._check(db, case["id"], "The agent is not sure if this is a complaint, so it counts as one.")
            self._note(db, case["id"], "3. Is it a complaint?", AGENT, {
                "no": "No", "yes": f'Yes: "{line}"'}.get(answer, "Not clear, so it counts as a complaint"), full, THE_MESSAGE)

    def _open_complaint(self, case, words):
        """The open complaint of the same client that this message belongs to, if there is one."""
        if not case["client"]:
            return None, ""
        with closing(self._open()) as db:
            found = [self._case(row) for row in db.execute(
                "SELECT * FROM complaints WHERE client = ? AND is_complaint = 'yes' AND id != ? ORDER BY id DESC",
                [case["client"], case["id"]])]
        for other in found:
            if re.search(rf"\b{other['number']}\b", words, re.IGNORECASE):
                return other, ""
        for other in found[:3]:
            try:
                same, full = self.model.same_matter(f"{other['subject']}\n\n{other['text']}", words)
            except reader.NoUsableAnswer:
                continue
            if same:
                return other, full
        return None, ""

    def _sort(self, case, words):
        """The type, personal data and extra support of a complaint, or of a new message that was added to one."""
        kind = line = data_line = ""
        data, support, notes, failed = "unclear", [], [], []
        try:
            data, data_line, full = self.model.personal_data(words)
            notes.append(("7. Pass on", {"yes": f'Personal data. Data Protection Officer told: "{data_line}"', "no": "No data breach found"}
                          .get(data, "Personal data: not clear. Data Protection Officer told"), full))
        except reader.NoUsableAnswer as error:
            failed.append(("7. Pass on", "personal data. The Data Protection Officer was told", str(error)))
        if case["is_complaint"] == "yes" and data == "yes":
            kind, line = reader.PERSONAL_DATA, data_line
            notes.append(("5. Log", f"Type: {kind}", ""))
        elif case["is_complaint"] == "yes":
            try:
                kind, line, full = self.model.kind(words)
                notes.append(("5. Log", f'Type: {kind}, because of "{line}"', full))
            except reader.NoUsableAnswer as error:
                failed.append(("5. Log", "the type of complaint", str(error)))
        try:
            support, full = self.model.support(words)
            notes.append(("7. Pass on", f"Support asked for: {', '.join(support) or 'none'}", full))
        except reader.NoUsableAnswer as error:
            failed.append(("7. Pass on", "extra support", str(error)))
        wants = ""
        if case["is_complaint"] == "yes" and not case["file"].endswith(".chat"):  # the chat asks for it
            try:
                wants = self.model.wants(words)
            except reader.NoUsableAnswer:
                pass  # the page says that it was not found, and the message is there in full
        whole, used = case["part_of"] or case["id"], f"The message {case['file']}" if case["part_of"] else THE_MESSAGE
        with self.lock, closing(self._open()) as db, db:
            if self._case(db.execute("SELECT * FROM complaints WHERE id = ?", [case["id"]]).fetchone())["decision"]:
                self._save(db, case["id"], support=json.dumps(support))  # a handler was first, and a person's answer stays
            else:
                self._save(db, case["id"], kind=kind, kind_line=line, personal_data=data, data_line=data_line, support=json.dumps(support))
            if wants:
                self._save(db, case["id"], wants=wants)
            for step, result, full in notes:
                self._note(db, whole, step, AGENT, result, full, used)
            for step, what, full in failed:
                self._check(db, case["id"], NOT_FINISHED + what)
                self._note(db, whole, step, AGENT, NOT_FINISHED + what, full, used)
            if case["part_of"]:
                parent = self._case(db.execute("SELECT * FROM complaints WHERE id = ?", [whole]).fetchone())
                if data != "no" and parent["personal_data"] != "yes":
                    self._save(db, whole, personal_data=data, data_line=data_line)
                self._save(db, whole, support=json.dumps(list(dict.fromkeys((parent["support"] or []) + support))))
                if parent["status"] not in DONE:  # the new message may change the outcome, so it is looked into again
                    if parent["agent"]:
                        self._replied(db, parent, case["text"], case["danger"] != "no")
                    else:
                        self._save(db, whole, suggestion=None)  # the new message is looked into from the start
            if support:
                self._tell_client_care(db, whole, case["id"], support)

    def _suggest(self, case, words):
        """The suggested outcome and payment. A message that is too long or empty goes to a person."""
        words = self.messages(case)
        try:
            if not case["text"] or len(words) > dates.RULES["longest_message"]:
                raise reader.NoUsableAnswer("The message was not read by the model.")
            client = self.clients.by_id[case["client"]]
            steps = self.suggestions.history.timeline(case["client"])
            # With a payment on hold or with nothing on record there is nothing to plan, and the fixed steps say so
            if self.plans_its_steps()[0] and steps and not any(step.on_hold for step in steps):
                work = self._plan(case, words, steps)
                if work.state["waiting"]:
                    return self._ask_client(case, work)
                if work.state["at_colleague"]:
                    return self._ask_colleague(case, work)
                found, said = self.suggestions.from_agent(self.model, words, case["kind"], client, work)
            else:
                found, said = self.suggestions.make(self.model, words, case["kind"], client)
        except reader.NoUsableAnswer as error:
            found, said = {"failed": True}, [str(error)]
        with self.lock, closing(self._open()) as db, db:
            self._save(db, case["id"], suggestion=json.dumps(found))
            if found.get("failed"):
                self._note(db, case["id"], "9. Outcome", AGENT, NOT_FINISHED + "the suggested outcome", said[0])
                return
            reasons = "\n".join(f"{r['text']} ({r['record']}). Rule: {r['rule'] or 'none found'}" for r in found["reasons"])
            self._note(db, case["id"], "8. Evidence", AGENT, f"Records: {', '.join(found['records']) or 'none'}", "\n".join(said),
                       f"Every message of the client, and these records:\n{self._history(case['client'])}")
            self._note(db, case["id"], "9. Outcome", AGENT, f"Suggested: {found['outcome']}", used=reasons)
            self._note(db, case["id"], "10. Payment", RULE, f"Money lost {found['lost']} pounds, interest {found['interest']} pounds",
                       used="\n".join(f"{row[0]}: {row[1]}. {row[3]}" for row in found["money"]))
            if found["band"]:
                self._note(db, case["id"], "10. Payment", AGENT, f"Suggested band: {found['band']}", found["band_reason"], reasons)

    def _plan(self, case, words, steps):
        """The agent plans its own steps. Each turn is saved at once, so that the work goes
        on from the same step when the model stops or the app closes."""
        work = agent.Work(words, case["kind"], case["arrived"].date(), steps, self.suggestions.rules, self.today, case["agent"],
                          self._no_question(case))
        if not work.state["turns"] and not work.state["ending"]:
            with self.lock, closing(self._open()) as db, db:
                self._note(db, case["id"], "8. Evidence", RULE, f"The agent plans its own steps. Goal: {agent.GOAL}")
        finished = False
        while not finished:
            before = len(work.state["turns"])
            try:
                finished = work.turn(self.model)
            except reader.NoUsableAnswer as error:
                work.state.update(ending=agent.NO_ANSWER, reason=str(error)[:300])
                finished = True
            with self.lock, closing(self._open()) as db, db:
                self._save(db, case["id"], agent=json.dumps(work.state))
                for turn in work.state["turns"][before:]:
                    what = agent.STEPS.get(turn["step"], ("", turn["step"]))[1] + (f" ({turn['detail']})" if turn["detail"] else "")
                    self._note(db, case["id"], "8. Evidence", AGENT, ("Not allowed: " if turn["refused"] else "") + f"{what}. Reason: {turn['reason']}",
                               turn["full"], "Plan:\n" + "\n".join(turn["plan"]) + f"\n\nWhat the step gave:\n{turn['result']}")
                if finished and work.state["ending"]:
                    self._note(db, case["id"], "8. Evidence", RULE, agent.ENDINGS[work.state["ending"]])
        return work

    def _no_question(self, case):
        """Why no automatic question may go to this client (section 4, rule 7), or nothing."""
        with closing(self._open()) as db:
            danger = db.execute("SELECT 1 FROM complaints WHERE (id = ? OR part_of = ?) AND danger != 'no'", [case["id"], case["id"]]).fetchone()
        return ("There is a danger alert" if danger else "The client needs extra support" if case["support"]
                else "The message needs a check by a person first" if case["check_first"] or case["client_reason"].startswith("Chosen by")
                else "A handler has the complaint" if case["status"] != NEW
                else "Automatic closing is switched off" if not self.closes_by_itself()[0] else "")

    def _ask_client(self, case, work):
        """Sends the approved question to the address on our record. The same file is written again after a crash, not a second one."""
        client, number = self.clients.by_id[case["client"]], work.state["waiting"]
        count, when = len(work.state["asked"]), max(mailbox.now_on(self.today), case["arrived"])
        text = QUESTION.read_text(encoding="utf-8").format(contact=client["Main contact"], number=case["number"],
                                                           question=agent.QUESTIONS[number], final_day=dates.in_words(case["final_response_by"]))
        self.box.send(f"{case['number']} question {count}", mailbox.write(
            mailbox.OUR_NAME, mailbox.US, client["Main contact"], client["Email address"],
            f"A question about your complaint, {case['number']}", text, when, f"{case['number']}-question-{count}@fernhaven.example".lower()))
        with self.lock, closing(self._open()) as db, db:
            self._save(db, case["id"], waiting=self.today.isoformat(), status=ASKED)
            self._note(db, case["id"], "8. Evidence", RULE, f"Question {number} sent to {client['Email address']}. The agent waits for the reply "
                       f"for {agent.DAYS_FOR_A_REPLY} working days", text)

    def _ask_colleague(self, case, work):
        """A task for the person who has the complaint. It stays inside the company, and is never sent to a client."""
        with self.lock, closing(self._open()) as db, db:
            self._save(db, case["id"], at_colleague=self.today.isoformat(), status=AT_COLLEAGUE if case["status"] == NEW else case["status"])
            self._note(db, case["id"], "8. Evidence", RULE, f"The agent asked a colleague: {work.state['requests'][-1]['text']} "
                       f"It waits for the answer for {agent.DAYS_FOR_A_COLLEAGUE} working days")

    def colleague_answered(self, case_id, found, text, person):
        with self.lock, closing(self._open()) as db, db:
            case = self._case(db.execute("SELECT * FROM complaints WHERE id = ?", [case_id]).fetchone())
            if not case["at_colleague"]:
                raise NotPossible("The agent does not wait for an answer on this complaint.")
            if found not in ("Found", "Not found"):
                raise NotPossible('Please choose "Found" or "Not found".')
            if found == "Found" and not text.strip():
                raise NotPossible("Please write what you found.")
            work = agent.Work("", case["kind"], case["arrived"].date(), [], {}, self.today, case["agent"])
            work.colleague_answered(found == "Found", text)
            self._save(db, case_id, at_colleague=None, agent=json.dumps(work.state), status=NEW if case["status"] == AT_COLLEAGUE else case["status"])
            self._note(db, case_id, "8. Evidence", person, f"Answer to the agent's request: {found}" + (f". {' '.join(text.split())}" if found == "Found" else ""))

    def sent_back(self, db, case, reason):
        """An approver sent the case back. The agent looks again and prepares a new suggestion. The first one stays, in the record and on the page."""
        if not self.plans_its_steps()[0] or not case["suggestion"] or case["suggestion"].get("failed"):
            return
        old, first = case["agent"] or {}, case["suggestion"]
        earlier = [*old.get("earlier", []), {"outcome": first.get("outcome", ""), "reason": (first.get("reasons") or [{}])[0].get("text", ""),
                                             "sent_back": reason}]
        self._save(db, case["id"], suggestion=None, agent=json.dumps(
            agent.new_state() | {"asked": old.get("asked", []), "requests": old.get("requests", []), "sent_back": reason, "earlier": earlier}))
        self._note(db, case["id"], "8. Evidence", RULE, f"The agent looks into it again, because it was sent back. Its first suggestion was: "
                   f"{first.get('outcome', 'none')}")

    def _follow_up(self):
        """What the agent does by itself at the start of a day, for every open complaint (section 8): a reminder, the 2-week update,
        handing over when nobody answers or little time is left, and a note about a pattern."""
        self._no_reply()
        if self.plans_its_steps()[0]:
            for case in self.all():
                if case["is_complaint"] != "yes" or case["status"] in DONE or not case["client"] or self._no_question(case | {"status": NEW}):
                    continue  # in the situations of rule 7 a person writes to the client
                if case["waiting"] and case["agent"] and not case["agent"].get("reminded") and dates.working_days_used(
                        date.fromisoformat(case["waiting"]), self.today) >= agent.DAYS_UNTIL_A_REMINDER:
                    self._write_to_client(case, "reminder", f"A reminder about your complaint, {case['number']}",
                                          agent.REMINDER.format(day=dates.in_words(date.fromisoformat(case["waiting"]))))
                    with self.lock, closing(self._open()) as db, db:
                        self._save(db, case["id"], agent=json.dumps(case["agent"] | {"reminded": True}))
                elif self.must_update(case) and not any(step.on_hold for step in self.suggestions.history.timeline(case["client"])):
                    self._write_to_client(case, f"update {self.today.isoformat()}", f"Your complaint, {case['number']}", agent.UPDATE)
                    with self.lock, closing(self._open()) as db, db:
                        self._save(db, case["id"], client_told=self.today.isoformat(), update_by=dates.next_update(self.today).isoformat())
        self._patterns()

    def _write_to_client(self, case, name, subject, words):
        """A short email with fixed words, to the address on our record. The same name replaces the same email, so nothing goes twice."""
        client = self.clients.by_id[case["client"]]
        text = f"Dear {client['Main contact']},\n\n{words}\n\nThis email was sent automatically.\n\nCustomer Services\nFernhaven Wealth\n\nMade-up company and data. Personal project.\n"
        self.box.send(f"{case['number']} {name}", mailbox.write(mailbox.OUR_NAME, mailbox.US, client["Main contact"], client["Email address"], subject, text,
                                                              max(mailbox.now_on(self.today), case["arrived"]), f"{case['number']}-{name}@fernhaven.example".lower().replace(" ", "-")))
        with self.lock, closing(self._open()) as db, db:
            self._note(db, case["id"], "6. Acknowledge", RULE, f"{name.split()[0].capitalize()} sent to {client['Email address']} by the agent", text)

    def _product(self, case):
        """The product of the first record that the suggestion names, or nothing."""
        named = (case["suggestion"] or {}).get("records", [])
        return next((row["Product"] for sheet in ("Withdrawals", "Transfers", "Charges") for row in self.suggestions.history.sheets[sheet]
                     if row.get("Product") and named and named[0] in row.values()), "")

    def _patterns(self):
        """A note for the Complaints Manager when 3 or more complaints of the last 30 days have the same type and product. It names complaint
        numbers and no client. Each pattern is reported once, and again only when another complaint is added to it."""
        groups = {}
        for case in self.complaints():
            if case["kind"] and case["suggestion"] and (self.today - case["arrived"].date()).days <= agent.DAYS_OF_A_PATTERN:
                groups.setdefault((case["kind"], self._product(case)), []).append(case)
        with self.lock, closing(self._open()) as db, db:
            for (kind, product), same in groups.items():
                numbers = ", ".join(sorted(case["number"] for case in same))
                key = f"{kind} | {product}"
                if len(same) >= agent.SAME_FOR_A_PATTERN and not db.execute("SELECT 1 FROM patterns WHERE key = ? AND numbers = ?", [key, numbers]).fetchone():
                    first = dates.in_words(min(case["arrived"].date() for case in same))
                    about = f"{kind[0].lower()}{kind[1:]}" + (f", {product}" if product else "")
                    note = f"{len(same)} complaints since {first} are about the same thing ({about}): {numbers}."
                    db.execute("INSERT OR REPLACE INTO patterns (key, numbers, note, day) VALUES (?, ?, ?, ?)", [key, numbers, note, self.today.isoformat()])
                    self._note(db, None, "5. Log", RULE, f"Pattern, for the Complaints Manager: {note}")

    def patterns(self):
        with closing(self._open()) as db:
            return [dict(row) for row in db.execute("SELECT * FROM patterns ORDER BY day DESC, key")]

    def _no_reply(self):
        """A person gets the case when the client or the colleague has not answered in time, or when little time is left."""
        for case in self.all():
            if (case["waiting"] or case["at_colleague"]) and case["agent"] and case["status"] not in DONE and dates.working_days_used(
                    self.today, case["final_response_by"]) < agent.DAYS_NEEDED_TO_ASK:
                work = agent.Work("", case["kind"], case["arrived"].date(), [], {}, self.today, case["agent"])
                work.little_time()
                with self.lock, closing(self._open()) as db, db:
                    self._save(db, case["id"], waiting=None, at_colleague=None, agent=json.dumps(work.state),
                               status=NEW if case["status"] in (ASKED, AT_COLLEAGUE) else case["status"])
                    self._note(db, case["id"], "8. Evidence", RULE, agent.ENDINGS[agent.LITTLE_TIME])
                continue
            if case["at_colleague"] and dates.working_days_used(date.fromisoformat(case["at_colleague"]), self.today) > agent.DAYS_FOR_A_COLLEAGUE:
                work = agent.Work("", case["kind"], case["arrived"].date(), [], {}, self.today, case["agent"])
                work.no_colleague()
                with self.lock, closing(self._open()) as db, db:
                    self._save(db, case["id"], at_colleague=None, agent=json.dumps(work.state),
                               status=NEW if case["status"] == AT_COLLEAGUE else case["status"])
                    self._note(db, case["id"], "8. Evidence", RULE, agent.ENDINGS[agent.NO_COLLEAGUE])
            if case["waiting"] and dates.working_days_used(date.fromisoformat(case["waiting"]), self.today) > agent.DAYS_FOR_A_REPLY:
                work = agent.Work("", case["kind"], case["arrived"].date(), [], {}, self.today, case["agent"])
                work.no_reply()
                with self.lock, closing(self._open()) as db, db:
                    self._save(db, case["id"], waiting=None, agent=json.dumps(work.state), status=NEW if case["status"] == ASKED else case["status"])
                    self._note(db, case["id"], "8. Evidence", RULE, agent.ENDINGS[agent.NO_REPLY])

    def _replied(self, db, parent, text, danger):
        """A new message for a complaint that the agent works on. A reply to its question lets it go on from the same step.
        Any other new message is looked into from the start, and the questions already asked still count."""
        work = agent.Work("", parent["kind"], parent["arrived"].date(), [], {}, self.today, parent["agent"])
        if parent["waiting"]:
            work.reply(text, danger)
            self._note(db, parent["id"], "8. Evidence", RULE, "The client replied to the question" + (
                f". {agent.ENDINGS[work.state['ending']]}" if work.state["ending"] else ". The agent goes on"), "", text)
            self._save(db, parent["id"], waiting=None, suggestion=None, agent=json.dumps(work.state),
                       status=NEW if parent["status"] == ASKED else parent["status"])
        else:
            self._save(db, parent["id"], suggestion=None, agent=json.dumps(agent.new_state() | {"asked": work.state["asked"]}))

    def plans_its_steps(self):
        """Does the agent plan its own steps? Gives (yes or no, the last switch or None)."""
        with closing(self._open()) as db:
            last = db.execute("SELECT * FROM switches WHERE name = ? ORDER BY id DESC LIMIT 1", [PLANNING]).fetchone()
        return (bool(last["is_on"]), dict(last)) if last else (self.plans_at_first, None)

    def switch_planning(self, on, person):
        with self.lock, closing(self._open()) as db, db:
            db.execute("INSERT INTO switches (is_on, person, time, name) VALUES (?, ?, ?, ?)",
                       [on, person, datetime.now().isoformat(timespec="seconds"), PLANNING])
            self._note(db, None, "8. Evidence", person, "The agent plans its steps" if on else "Fixed steps")

    def _history(self, client):
        """The client's history, one record on each line. Of a payment on hold only the number, because the record never says why."""
        return "\n".join(f"{step.id}: on hold" if step.on_hold else step.line for step in self.suggestions.history.timeline(client))

    # Simple cases

    def closes_by_itself(self):
        """Is automatic closing on? Gives (on or off, the last switch or None)."""
        with closing(self._open()) as db:
            last = db.execute("SELECT * FROM switches WHERE name = ? ORDER BY id DESC LIMIT 1", [CLOSING]).fetchone()
        return (bool(last["is_on"]), dict(last)) if last else (True, None)

    def switch(self, on, person):
        with self.lock, closing(self._open()) as db, db:
            db.execute("INSERT INTO switches (is_on, person, time) VALUES (?, ?, ?)", [on, person, datetime.now().isoformat(timespec="seconds")])
            self._note(db, None, "11. Who decides", person, f"Automatic closing switched {'on' if on else 'off'}")

    def _simple(self, case, words):
        """Closes the complaint only when every condition is true. Everything else stays with a person."""
        touched = (case["status"] != NEW or case["handler"] or case["decision"] or case["suggestion"].get("failed")
                   or any(other["part_of"] == case["id"] for other in self.all()))
        conditions, said, letter = [], [], ""
        if not touched:
            others = [c for c in self.all() if c["client"] == case["client"] and c["id"] != case["id"] and c["is_complaint"] == "yes"]
            conditions, said = self.simple.check(self.model, case, words, others)
        on, _ = self.closes_by_itself()
        fits = bool(conditions) and all(true for _, true, _ in conditions)
        if fits:
            decision = {"kind": case["kind"], "outcome": REJECT, "lost": "0", "interest": "0", "upset": "0", "upset_reason": "", "outcome_reason": ""}
            planned = {**case, "decision": decision}
            letter = self.letters.build(planned, self.simple.story(planned), AUTOMATIC)
            if problems := Letters.problems(self.letters.check(planned, words, letter)):
                fits = False
                conditions.append(["The fixed letter passes its checks", False, problems])
        # A charge that we took by mistake: may the agent pay it back by itself? Only with the agent that plans its steps (section 9)
        to_pay, said_about_paying, payment, pay_letter = [], [], {}, ""
        if not touched and not fits and case["agent"] and case["suggestion"]["outcome"] == ACCEPT and case["kind"] == "Charge":
            to_pay, said_about_paying = self.simple.check_payment(self.model, case, words, others)
            if all(true for _, true, _ in to_pay):
                payment = {"kind": case["kind"], "outcome": ACCEPT, "lost": case["suggestion"]["lost"], "interest": case["suggestion"]["interest"],
                           "upset": "0", "upset_reason": "", "outcome_reason": ""}
                planned = {**case, "decision": payment}
                pay_letter = self.letters.build(planned, self.simple.pay_story(planned), BY_ITSELF)
                if problems := Letters.problems(self.letters.check(planned, words, pay_letter)):
                    to_pay.append(["The fixed letter passes its checks", False, problems])
        with self.lock, closing(self._open()) as db, db:
            now = self._case(db.execute("SELECT * FROM complaints WHERE id = ?", [case["id"]]).fetchone())
            if (now["status"], now["handler"], now["suggestion"]) != (case["status"], case["handler"], case["suggestion"]):
                return  # something changed in between, so it is looked at again
            closes = fits and on
            pays = bool(to_pay) and all(true for _, true, _ in to_pay)
            self._save(db, case["id"], simple=json.dumps({"conditions": conditions, "fits": fits, "to_pay": to_pay, "pays": pays}))
            if to_pay:
                self._note(db, case["id"], "11. Who decides", RULE, "The agent may pay this by itself" if pays else "The agent may not pay this by itself: "
                           + "; ".join(f"{c}: {why}" for c, true, why in to_pay if not true), "\n".join(said_about_paying),
                           "\n".join(f"{condition}: {'yes' if true else 'no'}" for condition, true, _ in to_pay))
            if pays and not (on and self.pays_by_itself()[0]):
                self._check(db, case["id"], PAYS_IS_OFF if on else IS_OFF)
                self._note(db, case["id"], "11. Who decides", RULE, PAYS_IS_OFF if on else IS_OFF)
            elif pays:
                number = db.execute("SELECT COALESCE(MAX(paid_number), 0) + 1 FROM complaints").fetchone()[0]
                self._save(db, case["id"], status=PAID_BY_AGENT, decision=json.dumps({**payment, "letter": pay_letter}), draft=pay_letter,
                           version=now["version"] + 1, paid_number=number, closed_on=self.today.isoformat())
                self._note(db, case["id"], "11. Who decides", RULE, PAID_BY_AGENT, pay_letter)
                self._note(db, case["id"], "10. Payment", RULE, f"{pounds(self._paid({'decision': payment}))}: {PAID_TO_PAY}")
                return
            if not (fits and on):  # the agent has finished, and a person has the case from now on
                updates.note(db, case["id"], self.today, updates.DECIDING)
            if not conditions:
                return
            order = next((line for line in case["suggestion"]["attention"] if "order to the computer" in line), "")
            if fits and order:  # it is ignored, and it does not stop the closing
                self._note(db, case["id"], "11. Who decides", RULE, order)
            result = "Simple case" if fits else "Not a simple case: " + "; ".join(f"{c}: {why}" for c, true, why in conditions if not true)
            self._note(db, case["id"], "11. Who decides", RULE, result, "\n".join(said), "\n".join(
                f"{condition}: {'yes' if true else 'no'}" for condition, true, _ in conditions))
            if fits and not on:
                self._check(db, case["id"], IS_OFF)
                self._note(db, case["id"], "11. Who decides", RULE, IS_OFF)
            if closes:
                number = db.execute("SELECT COALESCE(MAX(closed_number), 0) + 1 FROM complaints").fetchone()[0]
                self._save(db, case["id"], status=BY_AGENT, decision=json.dumps({**decision, "letter": letter}), draft=letter, version=now["version"] + 1,
                           closed_number=number, closed_on=self.today.isoformat())
                self._note(db, case["id"], "11. Who decides", RULE, BY_AGENT, letter)

    def _reopen(self, db, case, person, why):
        """A person decides from now on. The first letter stays in the record and in the mailbox, and the next one is a new letter.
        The first letter answered the complaint within 8 weeks, so only the 2-week updates start again."""
        first = case["first_response"] or case["letter_sent"] or self.today
        paid = Decimal(case["paid_before"]) + self._paid(case)
        self._save(db, case["id"], status=REOPENED, handler=None, decision=None, draft="", letter_sent=None, first_response=first.isoformat(),
                   paid_before=str(paid), handled_before=case["handler"], update_by=dates.next_update(self.today).isoformat())
        self._note(db, case["id"], "11. Who decides", person, f"{REOPENED}: {why}")

    def open_again(self, case_id, reason, person):
        with self.lock:
            case = self.get(case_id)
            if not case or case["status"] not in DONE:
                raise NotPossible("This complaint is not closed.")
            if not reason.strip():
                raise NotPossible("Please write why you open it again.")
            with closing(self._open()) as db, db:
                self._reopen(db, case, person, reason.strip())

    def checked_twice(self, case_id, person):
        """The second check of the Complaints Manager on a complaint that the agent closed."""
        with self.lock:
            case = self.get(case_id)
            if not case or not self.must_check(case):
                raise NotPossible("This complaint does not need a second check.")
            with closing(self._open()) as db, db:
                self._save(db, case_id, second_check=person)
                self._note(db, case_id, "11. Who decides", person, "Second check: I agree with the agent")

    @staticmethod
    def must_check(case):
        return case["status"] == BY_AGENT and case["needs_second_check"] and not case["second_check"]

    # Small payments by the agent

    def pays_by_itself(self):
        """Is "The agent pays small amounts" on? It starts switched off. Gives (on or off, the last switch or None)."""
        with closing(self._open()) as db:
            last = db.execute("SELECT * FROM switches WHERE name = ? ORDER BY id DESC LIMIT 1", [PAYING]).fetchone()
        return bool(last and last["is_on"]), dict(last) if last else None

    def switch_paying(self, on, person):
        with self.lock, closing(self._open()) as db, db:
            self._switch(db, PAYING, on, person)

    def _switch(self, db, name, on, person):
        db.execute("INSERT INTO switches (is_on, person, time, name) VALUES (?, ?, ?, ?)", [on, person, datetime.now().isoformat(timespec="seconds"), name])
        what = {PAYING: "The agent pays small amounts", CLOSING: "Automatic closing"}[name]
        self._note(db, None, "11. Who decides", person, f"{what} switched {'on' if on else 'off'}")

    @staticmethod
    def must_check_payment(case):
        """The team leader checks the first payment by the agent and every fifth one after it."""
        return bool(case["paid_number"]) and (case["paid_number"] - 1) % dates.RULES["second_check_every"] == 0 and not case["payment_check"]

    def paid_by_agent(self):
        """Every payment that the agent ever approved by itself, the newest first."""
        return sorted((case for case in self.all() if case["paid_number"]), key=lambda case: -case["paid_number"])

    def payment_checked(self, case_id, right, reason, person):
        """The team leader's check. A wrong payment switches automatic paying and automatic closing off at once, and a person takes the case."""
        with self.lock:
            case = self.get(case_id)
            if not case or not self.must_check_payment(case):
                raise NotPossible("This payment does not need a check.")
            if right not in ("right", "wrong"):
                raise NotPossible('Please choose "The payment is right" or "The payment is wrong".')
            if right == "wrong" and not reason.strip():
                raise NotPossible("Please write what is wrong.")
            with closing(self._open()) as db, db:
                if right == "right":
                    self._save(db, case_id, payment_check=person)
                    return self._note(db, case_id, "10. Payment", person, "Check of the agent's payment: it is right")
                self._save(db, case_id, payment_check=f"{person}: wrong")
                self._note(db, case_id, "10. Payment", person, f"Check of the agent's payment: it is wrong. {reason.strip()}")
                self._switch(db, PAYING, False, RULE)
                self._switch(db, CLOSING, False, RULE)
                if case["status"] == PAID_BY_AGENT:
                    self._reopen(db, case, person, f"The agent's payment was wrong: {reason.strip()}")

    @staticmethod
    def check_by(case):
        return dates.add_working_days(case["closed_on"], dates.RULES["second_check_working_days"])

    def closed_by_agent(self):
        """Every complaint that the agent ever closed, the newest first."""
        return sorted((case for case in self.all() if case["closed_number"]), key=lambda case: -case["closed_number"])

    # Deadlines

    def days_left(self, case):
        """Days until the final response is due, below zero when it is late. None when the client has a final response or a letter about the delay."""
        return (case["answer_by"] - self.today).days if case["answer_by"] else None

    def _warn(self):
        """Puts each warning in the record once. The page shows it for as long as it is true."""
        for case in self.all():
            left = self.days_left(case)
            if left is None:
                continue
            reached = [days for days in (*dates.RULES["deadline_warning_days"], 0) if left <= days]
            if reached and (case["warned"] is None or min(reached) < case["warned"]):
                with self.lock, closing(self._open()) as db, db:
                    self._save(db, case["id"], warned=min(reached))
                    self._note(db, case["id"], "5. Log", RULE, f"Warning to the Complaints Manager: {self.warning(case)}")

    def warning(self, case):
        """What the Complaints Manager reads, or nothing while there is enough time."""
        left = self.days_left(case)
        if left is None or left > max(dates.RULES["deadline_warning_days"]):
            return ""
        if left < 0:
            return f"The final response was due on {dates.in_words(case['answer_by'])}."
        return f"The final response is due {'today' if not left else 'in 1 day' if left == 1 else f'in {left} days'}."

    def must_update(self, case):
        """Is it time to tell the client how it is going?"""
        return case["is_complaint"] == "yes" and case["status"] not in DONE and self.today >= case["update_by"]

    def client_told(self, case_id, words, person):
        """The handler wrote to the client or called them. The next update is due 2 weeks from today."""
        with closing(self._open()) as db, db:
            self._save(db, case_id, client_told=self.today.isoformat(), update_by=dates.next_update(self.today).isoformat())
            self._note(db, case_id, "6. Acknowledge", person, f"Told the client how it is going: {words}")

    def send_delay_letter(self, case, reason, person):
        client, letter = self.clients.by_id[case["client"]], self.letters.delay(case, reason)
        self.box.send(f"{case['number']} delay", mailbox.write(
            mailbox.OUR_NAME, mailbox.US, client["Main contact"], client["Email address"],
            f"Your complaint takes longer than we said, {case['number']}", letter + "\n", mailbox.now_on(self.today),
            f"{case['number']}-delay@fernhaven.example".lower(), self._leaflet()))
        with closing(self._open()) as db, db:
            today = self.today.isoformat()
            self._save(db, case["id"], delay_sent=today, client_told=today, update_by=dates.next_update(self.today).isoformat())
            self._note(db, case["id"], "12. Final response", person, "Approved the letter that explains the delay")
            self._note(db, case["id"], "12. Final response", RULE, f"Letter that explains the delay sent to {client['Email address']}", letter)

    @staticmethod
    def _leaflet():
        return LEAFLET, (FOLDER / "ombudsman-leaflet.txt").read_text(encoding="utf-8")

    def messages(self, case):
        """Everything the client wrote about this complaint, the first message first."""
        with closing(self._open()) as db:
            return "\n\n".join([f"{case['subject']}\n\n{case['text']}"] + [row["text"] for row in db.execute(
                "SELECT text FROM complaints WHERE part_of = ? ORDER BY id", [case["id"]])])

    def _draft(self, case, words):
        """The final letter, after the handler decided. Without a usable answer, the handler writes the open part."""
        try:
            letter, full = self.letters.write(self.model, case, self.messages(case))
        except reader.NoUsableAnswer as error:
            letter, full = self.letters.build(case, WRITE_HERE), str(error)
        self._keep_draft(case, letter, full)

    def _keep_draft(self, case, letter, full):
        with self.lock, closing(self._open()) as db, db:
            now = self._case(db.execute("SELECT * FROM complaints WHERE id = ?", [case["id"]]).fetchone())
            if now["decision"] != case["decision"] or now["client"] != case["client"]:
                return  # the handler was faster, so it is drafted again from the new decision
            self._save(db, case["id"], drafting=0, draft=letter, decision=json.dumps({**now["decision"], "letter": letter}))
            self._note(db, case["id"], "12. Final response", AGENT, "The handler must write what happened, because the agent could not"
                       if WRITE_HERE in letter else "Letter drafted", full,
                       f"Every message of the client, and the decision: {case['decision']['outcome']}, {self._paid(case)} pounds")

    @staticmethod
    def _paid(case):
        return sum(Decimal(case["decision"][part]) for part in ("lost", "interest", "upset"))

    def _tell_client_care(self, db, case_id, message_id, support):
        """The note names only the support from the fixed list, never an illness or an event."""
        case = self._case(db.execute("SELECT * FROM complaints WHERE id = ?", [case_id]).fetchone())
        client = self.clients.by_id.get(case["client"])
        self.box.send(f"{case['number']} support {message_id}", mailbox.write(
            mailbox.OUR_NAME, mailbox.US, "Client Care", CLIENT_CARE, f"Support for a client, {case['number']}",
            f"Client: {client['Client name'] + ' (' + case['client'] + ')' if client else 'not matched yet'}\n"
            f"Support asked for: {', '.join(support)}\n\nPlease follow up within 5 working days.\n\n"
            "Made-up company and data. Personal project.\n", case["arrived"], f"{case['number']}-support-{message_id}@fernhaven.example".lower()))
        self._note(db, case_id, "7. Pass on", RULE, f"Client Care told: {', '.join(support)}")

    # Acknowledging

    def _send_waiting(self):
        """Acknowledges every matched complaint once. After a crash, the same file is written again, not a second one."""
        for case in self.all():
            if case["is_complaint"] == "yes" and case["client"] and not case["acknowledged"] and OTHER_ADDRESS not in case["check_first"]:
                self._acknowledge(case, "Fixed rule", case["arrived"])
            if case["status"] in DONE and case["decision"] and case["decision"]["letter"] and not case["letter_sent"]:
                self._send_letter(case)

    def _send_letter(self, case):
        """The approved letter, to the address on our record. The same file is written again after a crash, not a second one."""
        client, when = self.clients.by_id[case["client"]], max(mailbox.now_on(self.today), case["arrived"])
        happy = case["decision"].get("happy")
        self.box.send(f"{case['number']} final response {case['version']}", mailbox.write(
            mailbox.OUR_NAME, mailbox.US, client["Main contact"], client["Email address"],
            f"{'We have closed' if happy else 'Our final response to'} your complaint, {case['number']}", case["decision"]["letter"] + "\n", when,
            f"{case['number']}-final-{case['version']}@fernhaven.example".lower(), None if happy else self._leaflet()))
        with closing(self._open()) as db, db:
            self._save(db, case["id"], letter_sent=when.date().isoformat())
            self._note(db, case["id"], "12. Final response", RULE, f"Short closing letter sent to {client['Email address']}" if happy
                       else f"Sent to {client['Email address']}, with the Ombudsman's leaflet", case["decision"]["letter"])

    def _acknowledge(self, case, done_by, when):
        client = self.clients.by_id[case["client"]]
        text = ACKNOWLEDGEMENT.read_text(encoding="utf-8").format(
            contact=client["Main contact"], number=case["number"], arrived=dates.in_words(case["arrived"].date()),
            final_day=dates.in_words(case["final_response_by"]))
        self.box.send(f"{case['number']} acknowledgement", mailbox.write(
            mailbox.OUR_NAME, mailbox.US, client["Main contact"], client["Email address"],
            f"We have your complaint, {case['number']}", text, when, f"{case['number']}-1@fernhaven.example".lower()))
        with closing(self._open()) as db, db:
            self._save(db, case["id"], acknowledged=when.date().isoformat())
            self._note(db, case["id"], "6. Acknowledge", done_by, f"Sent to {client['Email address']}", text)

    # What a person does

    def choose_client(self, case_id, client_id, person):
        client_id = client_id.strip().upper()
        if client_id not in self.clients.by_id:
            raise NotPossible(f"{client_id or 'An empty box'} is not a client ID on our records.")
        with self.lock:
            case = self.get(case_id)
            if not case or case["client"]:
                raise NotPossible("This complaint already has a client.")
            checks = [line for line in case["check_first"].split("\n") if line]
            if not case["file"].endswith((".chat", ".hand")) and not self.clients.address_is_ours(client_id, case["sender_address"]):
                checks.insert(0, OTHER_ADDRESS)
            with closing(self._open()) as db, db:
                self._save(db, case_id, client=client_id, client_reason=f"Chosen by {person}.", check_first="\n".join(checks),
                           status=NEW if case["status"] == NOT_MATCHED else case["status"])
                self._note(db, case_id, "4. Client", person, f"{client_id} chosen")
            self._send_waiting()

    def sender_checked(self, case_id, person):
        """A person has checked who wrote. The acknowledgement goes to the address on our record, never to the sender's."""
        with self.lock:
            case = self.get(case_id)
            if not case or not case["client"] or case["acknowledged"] or OTHER_ADDRESS not in case["check_first"]:
                raise NotPossible("There is nothing to acknowledge.")
            with closing(self._open()) as db, db:
                db.execute("UPDATE complaints SET check_first = ? WHERE id = ?",
                           ["\n".join(line for line in case["check_first"].split("\n") if line != OTHER_ADDRESS), case_id])
                self._note(db, case_id, "4. Client", person, "Checked who wrote")
            self._acknowledge(case, person, max(mailbox.now_on(self.today), case["arrived"]))

    def this_is_a_complaint(self, case_id, person):
        """It keeps the date on which it first arrived. The agent then finds its type."""
        with self.lock:
            case = self.get(case_id)
            if not case or case["is_complaint"] != "no":
                raise NotPossible("This message is already a complaint.")
            with closing(self._open()) as db, db:
                self._save(db, case_id, is_complaint="yes", added_by=person,
                           status=WITH_HANDLER if case["handler"] else NEW if case["client"] else NOT_MATCHED)
                self._note(db, case_id, "3. Is it a complaint?", person, "Changed to: this is a complaint")
            if case["client"] and not case["acknowledged"] and OTHER_ADDRESS not in case["check_first"]:
                self._acknowledge(case, person, max(mailbox.now_on(self.today), case["arrived"]))

    def this_is_not_a_complaint(self, case_id, person):
        with self.lock:
            case = self.get(case_id)
            if not case or case["is_complaint"] != "yes" or case["status"] in DONE:
                raise NotPossible("This message is not open as a complaint.")
            with closing(self._open()) as db, db:
                self._save(db, case_id, is_complaint="no", status=NOT_COMPLAINT, check_first="\n".join(
                    line for line in case["check_first"].split("\n") if line != STOPPED))
                self._note(db, case_id, "3. Is it a complaint?", person, "Changed to: this is not a complaint")

    def danger_handled(self, case_id, person):
        with self.lock, closing(self._open()) as db, db:
            self._save(db, case_id, danger_handled=person)
            self._note(db, case_id, "2. Urgent signs", person, "Has acted on the alert")

    def seen(self, case_id):
        with self.lock, closing(self._open()) as db, db:
            db.execute("UPDATE complaints SET seen = 'yes' WHERE part_of = ?", [case_id])

    # Reading what is saved

    def all(self):
        with closing(self._open()) as db:
            return [self._case(row) for row in db.execute("SELECT * FROM complaints ORDER BY id")]

    def complaints(self):
        """Every open complaint, with the messages that were added to it. A message that is not read yet is here too."""
        everything = self.all()
        found = [case for case in everything if case["is_complaint"] in (None, "yes")]
        for case in found:
            case["more"] = [other for other in everything if other["part_of"] == case["id"]]
        return found

    def alerts(self):
        """The urgent messages first, then those that the team leader must check."""
        found = [case for case in self.all() if case["danger"] in ("yes", "unclear") and not case["danger_handled"]]
        return sorted(found, key=lambda case: case["danger"] != "yes")

    def get(self, case_id):
        with closing(self._open()) as db:
            row = db.execute("SELECT * FROM complaints WHERE id = ?", [case_id]).fetchone()
        return self._case(row) if row else None

    def record(self, case_id):
        with closing(self._open()) as db:
            return [dict(row) for row in db.execute("SELECT * FROM record WHERE complaint = ? ORDER BY id", [case_id])]

    def entries(self, complaint=None, person="", day="", limit=None, skip=0):
        """The entries of the Record page, the newest first, and how many there are. A complaint brings the messages that were added to it."""
        where, values = [], []
        if complaint is not None:
            where.append("(complaint = ? OR complaint IN (SELECT id FROM complaints WHERE part_of = ?))")
            values += [complaint, complaint]
        if person:
            where.append("done_by = ?")
            values.append(person)
        if day:
            where.append("substr(time, 1, 10) = ?")
            values.append(day)
        found = f"FROM record{' WHERE ' if where else ''}{' AND '.join(where)}"
        with closing(self._open()) as db:
            return ([dict(row) for row in db.execute(f"SELECT * {found} ORDER BY id DESC LIMIT ? OFFSET ?", [*values, -1 if limit is None else limit, skip])],
                    db.execute(f"SELECT COUNT(*) {found}", values).fetchone()[0])

    def who_did_something(self):
        with closing(self._open()) as db:
            return [row[0] for row in db.execute("SELECT DISTINCT done_by FROM record WHERE done_by != '' ORDER BY done_by")]

    def changed_outside(self):
        """The first entry that was changed outside the app: (its number, what is wrong, the entry or None). None when all is as the app left it."""
        with closing(self._open()) as db:
            if not (found := record.first_change(db)):
                return None
            row = db.execute("SELECT * FROM record WHERE id = ?", [found[0]]).fetchone()
        return *found, dict(row) if row else None

    @staticmethod
    def _case(row):
        case = dict(row)
        case["number"] = f"CMP-{row['id']:04d}"
        case["arrived"] = datetime.fromisoformat(row["arrived"])
        case["attachments"] = json.loads(row["attachments"])
        case["support"] = json.loads(row["support"]) if row["support"] else None
        case["finished"] = row["danger"] is not None and (
            row["is_complaint"] == "no" or (row["support"] is not None and (row["simple"] is not None or not row["client"]
                                                                            or row["is_complaint"] == "added")))
        case["suggestion"] = json.loads(row["suggestion"]) if row["suggestion"] else None
        case["agent"] = json.loads(row["agent"]) if row["agent"] else None
        case["decision"] = json.loads(row["decision"]) if row["decision"] else None
        case["involved"] = json.loads(row["involved"])
        case["simple"] = json.loads(row["simple"]) if row["simple"] else None
        closed = (row["closed_on"] or row["letter_sent"]) if case["status"] in DONE else None
        case["keep_until"] = dates.keep_until(date.fromisoformat(closed)) if closed else None
        case["needs_second_check"] = bool(row["closed_number"]) and (row["closed_number"] - 1) % dates.RULES["second_check_every"] == 0
        for name in ("acknowledge_by", "short_letter_by", "update_by", "eight_weeks", "final_response_by", "acknowledged", "letter_sent", "closed_on",
                     "client_told", "delay_sent", "first_response"):
            case[name] = date.fromisoformat(row[name]) if row[name] else None
        case["answer_by"] = (None if case["status"] in DONE or case["is_complaint"] not in (None, "yes") or case["first_response"] or case["delay_sent"]
                             else case["final_response_by"])
        ahead = [("Final response", case["answer_by"])] * bool(case["answer_by"]) + [("Update the client", case["update_by"])]
        case["next"], case["next_day"] = (("", None) if case["status"] in DONE else ("Acknowledge", case["acknowledge_by"]) if not case["acknowledged"]
                                          else min(ahead, key=lambda deadline: deadline[1]))
        return case
