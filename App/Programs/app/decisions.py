"""What a person decides about a complaint: the handler, corrections, approval, and cover.

The agent only suggests. A handler accepts or changes each suggestion, then sends the case for approval. Every time it is sent,
it becomes a new version, and an approval counts for one version only. So any change means that everyone approves again.
"""
import json
import re
from contextlib import closing
from datetime import date, datetime
from decimal import Decimal

from app import approval, reader
from app.cases import CLOSED, DONE, NEW, OTHER_ADDRESS, RULE, SENT_BACK, WAITING, WITH_HANDLER, NotPossible
from app.dates import in_words
from app.history import pounds
from app.letters import Letters
from app.suggest import ACCEPT, OFFER, PERSON, REJECT

HANDLERS = ("handler1", "handler2")
APPROVERS = (approval.TEAM_LEADER, approval.MANAGER, approval.HEAD_OF_SERVICE, approval.HEAD_OF_COMPLIANCE)
OUTCOMES = (ACCEPT, OFFER, REJECT)
TYPES = (*reader.TYPES, reader.PERSONAL_DATA)
OWN_CASE = "You looked into this complaint, so another person must decide."
NOT_YOURS = "This complaint is not waiting for you."
NOT_HANDLER = "Only the handler of this complaint can do this."
TO_PAY = "Approved, for Payments to pay"
UPSET, LETTER = "Payment for upset and trouble", "Final letter"
# Why a final response takes longer than 8 weeks. The person who approves the letter picks one, and nobody writes their own
DELAYS = ("We are still waiting for papers from another company.", "We are still waiting for more details from you.",
          "We need more time to go through our records.")
# The lowest and highest amount of each band that the agent can suggest
LIMITS = dict(zip(reader.BANDS, (("0", "99.99"), ("100", "300"), ("300.01", "750"), ("750.01", "1500"))))


def amount(text, what):
    """An amount that a person typed, such as 75, 75.50 or £1,200. Anything else is refused, never guessed."""
    text = text.strip().removeprefix("£").strip()
    if not re.fullmatch(r"([0-9]{1,7}|[0-9]{1,3}(,[0-9]{3}){1,2})(\.[0-9]{1,2})?", text):
        raise NotPossible(f"{what}: please write an amount in pounds, such as 75 or 75.50.")
    return Decimal(text.replace(",", ""))


def in_band(paid, band):
    low, high = LIMITS.get(band, ("0", "0"))
    return Decimal(low) <= paid <= Decimal(high)


def start(case):
    """What the handler begins with: the agent's suggestion, or empty answers when there is none."""
    found = case["suggestion"] or {}
    if Decimal(case["paid_before"]):  # the first decision paid this already, and nothing may be paid twice
        found = {**found, "lost": "0", "interest": "0"}
    return {"kind": case["kind"] or "", "outcome": found.get("outcome", PERSON), "lost": found.get("lost", "0"),
            "interest": found.get("interest", "0"), "upset": "0", "upset_reason": "", "outcome_reason": "", "letter": ""}


def total(decision):
    return sum(Decimal(decision[part]) for part in ("lost", "interest", "upset"))


class Decisions:
    def __init__(self, cases, names):
        """`names` gives the person behind each sign-in name."""
        self.cases, self.names = cases, names
        with closing(cases._open()) as db, db:
            db.executescript("""
                -- Rows are only ever added to these three tables
                CREATE TABLE IF NOT EXISTS changes (
                    id INTEGER PRIMARY KEY, complaint INTEGER, part TEXT, before TEXT, after TEXT, reason TEXT, person TEXT, time TEXT);
                CREATE TABLE IF NOT EXISTS choices (
                    id INTEGER PRIMARY KEY, complaint INTEGER, version INTEGER, name TEXT, choice TEXT, reason TEXT, time TEXT);
                CREATE TABLE IF NOT EXISTS away (
                    id INTEGER PRIMARY KEY, name TEXT, away INTEGER, marked_by TEXT, time TEXT);""")

    @staticmethod
    def _now():
        return datetime.now().isoformat(timespec="seconds")

    def _case(self, case_id):
        case = self.cases.get(case_id)
        if not case or case["is_complaint"] != "yes":
            raise NotPossible("There is no open complaint with this number.")
        if case["status"] in DONE:
            raise NotPossible("This complaint is closed.")
        return case

    def _refuse(self, case_id, step, account, why):
        """An attempt that is not allowed stays in the record, also when it did not come from the page."""
        with closing(self.cases._open()) as db, db:
            self.cases._note(db, case_id, step, account["person"], f"Refused: {why}")
        raise NotPossible(why)

    # The Complaints Manager

    def choose_handler(self, case_id, name, account):
        with self.cases.lock:
            case = self._case(case_id)
            if name not in HANDLERS:
                raise NotPossible("Please choose a handler.")
            if name in case["involved"]:
                self._refuse(case_id, "9. Outcome", account, f"{self.names[name]} was involved, so another person must handle this complaint.")
            if not case["client"]:
                raise NotPossible("Please choose the client first.")
            if name == case["handler"]:
                return
            with closing(self.cases._open()) as db, db:
                self.cases._save(db, case_id, handler=name, status=WITH_HANDLER)
                self.cases._note(db, case_id, "9. Outcome", account["person"], f"Handler: {self.names[name]}")

    def mark_involved(self, case_id, names, account):
        """The whole list each time. A handler on the list loses the case, and an approval by someone on the list stops counting."""
        with self.cases.lock:
            case = self._case(case_id)
            names = [name for name in (*HANDLERS, *APPROVERS) if name in names]
            if names == case["involved"]:
                return
            with closing(self.cases._open()) as db, db:
                self.cases._save(db, case_id, involved=json.dumps(names))
                self.cases._note(db, case_id, "9. Outcome", account["person"],
                                 f"Involved in this complaint: {', '.join(self.names[n] for n in names) or 'nobody'}")
                if case["handler"] in names:
                    self.cases._save(db, case_id, handler=None, status=NEW)
                    self.cases._note(db, case_id, "9. Outcome", RULE, f"{self.names[case['handler']]} no longer handles it. Another handler is needed")
                elif case["status"] == WAITING and set(names) & set(self.approved(case)):
                    self.cases._save(db, case_id, version=case["version"] + 1)
                    self.cases._note(db, case_id, "11. Who decides", RULE, "The approval was cancelled, because the approver was involved")

    # The handler

    def save(self, case_id, new, reasons, account):
        """Saves the whole decision. Each difference from what was there needs a reason, and both versions stay."""
        with self.cases.lock:
            case = self._case(case_id)
            if account["name"] != case["handler"]:
                self._refuse(case_id, "9. Outcome", account, NOT_HANDLER)
            now, decision = case["decision"] or start(case), {}
            if new["kind"] not in TYPES:
                raise NotPossible("Please choose the type of complaint.")
            if new["outcome"] not in OUTCOMES:
                raise NotPossible("Please choose an outcome.")
            decision["kind"], decision["outcome"] = new["kind"], new["outcome"]
            for part, what in (("lost", "Money lost"), ("interest", "Interest"), ("upset", UPSET)):
                decision[part] = str(amount(new[part], what))
            decision["letter"] = new["letter"].replace("\r\n", "\n").strip()
            if new["outcome"] == REJECT and total(decision):
                raise NotPossible("A rejected complaint has no payment. Set the amounts to 0, or choose another outcome.")

            happy = (case["decision"] or {}).get("happy")
            changes = []
            for part, what in (("kind", "Type"), ("outcome", "Outcome"), ("lost", "Money lost"), ("interest", "Interest")):
                before, after, money = now[part], decision[part], part in ("lost", "interest")
                if Decimal(before) == Decimal(after) if money else before == after:
                    continue
                reason = reasons.get(part, "").strip()
                if not reason:
                    raise NotPossible(f"{what}: please write why you changed it.")
                changes.append((what, pounds(Decimal(before)) if money else before or "Not known", pounds(Decimal(after)) if money else after, reason))
            decision["outcome_reason"] = reasons.get("outcome", "").strip() or now.get("outcome_reason", "")
            band = (case["suggestion"] or {}).get("band", "")
            paid, reason = Decimal(decision["upset"]), reasons.get("upset", "").strip()
            same = case["decision"] and paid == Decimal(now["upset"])
            decision["upset_reason"] = reason or (now["upset_reason"] if same else "")
            if self._needs_reason(decision, band):
                raise NotPossible(f"{UPSET}: the amount is outside the suggested band ({band or 'none'}), so please write why.")
            if not same or reason:
                changes.append((UPSET, pounds(Decimal(now["upset"])) if case["decision"] else f"Band: {band or 'none'}", pounds(paid), reason))
            # A letter that nobody edited is drafted again when something else changes. A letter that a person edited stays
            draft_again = not decision["letter"] or bool(changes and (happy or decision["letter"] == case["draft"]))
            if happy and not draft_again:
                decision["happy"] = happy
            if decision["letter"] != now["letter"]:
                changes.append((LETTER, now["letter"], decision["letter"], ""))
            if case["decision"] and not changes and not draft_again:
                return  # nothing is different, so an approval stays

            with closing(self.cases._open()) as db, db:
                db.executemany("INSERT INTO changes (complaint, part, before, after, reason, person, time) VALUES (?, ?, ?, ?, ?, ?, ?)",
                               [(case_id, *change, account["person"], self._now()) for change in changes])
                self.cases._save(db, case_id, decision=json.dumps(decision), kind=decision["kind"], drafting=int(draft_again),
                                 status=WITH_HANDLER if case["status"] == WAITING else case["status"])
                self.cases._note(db, case_id, "9. Outcome", account["person"], f"Decided: {decision['outcome']}, {pounds(total(decision))} in total")
                for what, before, after, reason in changes:
                    self.cases._note(db, case_id, "12. Final response" if what == LETTER else "9. Outcome", account["person"], "Letter changed"
                                     if what == LETTER else f"{what}: {before}. Changed to {after}{f', because: {reason}' if reason else ''}")
                if decision["kind"] == reader.PERSONAL_DATA and case["personal_data"] != "yes":
                    self.cases._save(db, case_id, personal_data="yes")
                    self.cases._note(db, case_id, "7. Pass on", RULE, "Personal data. Data Protection Officer told")
                if case["status"] == WAITING:
                    self.cases._note(db, case_id, "11. Who decides", RULE, "Changed, so it is no longer waiting. Everyone must approve it again")

    def write_again(self, case_id, account):
        """A new draft in place of the letter that is there. The old one stays in the list of changes."""
        with self.cases.lock:
            case = self._case(case_id)
            if account["name"] != case["handler"]:
                self._refuse(case_id, "12. Final response", account, NOT_HANDLER)
            if not case["decision"] or case["status"] == WAITING:
                raise NotPossible("This is possible only before the complaint is sent for approval.")
            with closing(self.cases._open()) as db, db:
                db.execute("INSERT INTO changes (complaint, part, before, after, reason, person, time) VALUES (?, ?, ?, '', '', ?, ?)",
                           [case_id, LETTER, case["decision"]["letter"], account["person"], self._now()])
                # The usual letter, also when the client was happy with the short one before
                self.cases._save(db, case_id, drafting=1, decision=json.dumps({k: v for k, v in case["decision"].items() if k != "happy"}))
                self.cases._note(db, case_id, "12. Final response", account["person"], "Asked for a new draft")

    def client_is_happy(self, case_id, day, how, account):
        """The client accepted the outcome by the end of the 3rd working day. The short closing letter takes the place of the usual one."""
        with self.cases.lock:
            case = self._case(case_id)
            if account["name"] != case["handler"]:
                self._refuse(case_id, "12. Final response", account, NOT_HANDLER)
            if not case["decision"] or case["status"] == WAITING:
                raise NotPossible("Save your decision first. This is possible only before the complaint is sent for approval.")
            if case["first_response"]:
                raise NotPossible("The client already had a letter that closed this complaint, so this one needs the usual letter.")
            self._in_time(case)
            try:
                day = date.fromisoformat(day)
            except ValueError:
                raise NotPossible("Please choose the day on which the client told us.") from None
            if not case["arrived"].date() <= day <= self.cases.today:
                raise NotPossible("The client cannot have told us before the complaint arrived, or after today.")
            if not how.strip():
                raise NotPossible("Please write how the client told us, and what they said.")
            decision = {**case["decision"], "happy": {"day": day.isoformat(), "how": how.strip()}}
            decision["letter"] = letter = self.cases.letters.build({**case, "decision": decision}, "")
            with closing(self.cases._open()) as db, db:
                db.execute("INSERT INTO changes (complaint, part, before, after, reason, person, time) VALUES (?, ?, ?, ?, '', ?, ?)",
                           [case_id, LETTER, case["decision"]["letter"], letter, account["person"], self._now()])
                self.cases._save(db, case_id, decision=json.dumps(decision), draft=letter, drafting=0)
                self.cases._note(db, case_id, "12. Final response", account["person"], f"The client was happy on {in_words(day)}: {how.strip()}")
                self.cases._note(db, case_id, "12. Final response", RULE, "Short closing letter prepared")

    def _in_time(self, case):
        if self.cases.today > case["short_letter_by"]:
            raise NotPossible(f"The short closing letter was possible until {in_words(case['short_letter_by'])}, the 3rd working day. "
                              "This complaint needs the usual letter.")

    def tell_client(self, case_id, words, account):
        """The handler updated the client. Without a handler, the Complaints Manager does it."""
        with self.cases.lock:
            case = self._case(case_id)
            if account["name"] != (case["handler"] or approval.MANAGER):
                self._refuse(case_id, "6. Acknowledge", account, NOT_HANDLER)
            if not words.strip():
                raise NotPossible("Please write what you told the client.")
            self.cases.client_told(case_id, words.strip(), account["person"])

    # The letter that explains a delay

    def delay_waits_for(self, case):
        """8 weeks passed without a final response. Gives (who must approve the letter, problem)."""
        left = self.cases.days_left(case)
        if case["is_complaint"] != "yes" or not case["client"] or left is None or left > 0:
            return [], ""
        return approval.approvers(0, case["handler"], case["involved"], self.away())

    def delays(self, name):
        return [case for case in self.cases.complaints() if name in self.delay_waits_for(case)[0]]

    def approve_delay(self, case_id, reason, account):
        with self.cases.lock:
            case = self._case(case_id)
            if account["name"] not in self.delay_waits_for(case)[0]:
                self._refuse(case_id, "12. Final response", account, NOT_YOURS)
            if reason not in DELAYS:
                raise NotPossible("Please choose why it takes longer.")
            with closing(self.cases._open()) as db, db:
                db.execute("INSERT INTO choices (complaint, version, name, choice, reason, time) VALUES (?, ?, ?, ?, ?, ?)",
                           [case_id, case["version"], account["name"], "Approve the letter that explains the delay", reason, self._now()])
            self.cases.send_delay_letter(case, reason, account["person"])

    def check_letter(self, case):
        return self.cases.letters.check(case, self.cases.messages(case), case["decision"]["letter"])

    @staticmethod
    def _needs_reason(decision, band):
        return decision["outcome"] != REJECT and not in_band(Decimal(decision["upset"]), band) and not decision["upset_reason"]

    def send(self, case_id, account):
        with self.cases.lock:
            case = self._case(case_id)
            if account["name"] != case["handler"]:
                self._refuse(case_id, "11. Who decides", account, NOT_HANDLER)
            if case["status"] == WAITING:
                return  # pressed twice
            if not case["decision"]:
                raise NotPossible("Please save your decision first.")
            if case["decision"].get("happy"):
                self._in_time(case)
            if case["drafting"] or not case["decision"]["letter"]:
                raise NotPossible("The agent is still writing the letter. Please wait a moment.")
            if problems := Letters.problems(self.check_letter(case)):
                raise NotPossible(f"You cannot send this for approval yet. {problems}")
            if self._needs_reason(case["decision"], (case["suggestion"] or {}).get("band", "")):  # a new message can change the band
                raise NotPossible(f"{UPSET}: the suggested band has changed. Please check the amount, and write why it is outside the band.")
            case |= {"version": case["version"] + 1, "status": WAITING}
            names, problem = self.approvers(case)
            with closing(self.cases._open()) as db, db:
                self.cases._save(db, case_id, version=case["version"], status=WAITING)
                self.cases._note(db, case_id, "11. Who decides", account["person"], f"Version {case['version']} sent for approval")
                self.cases._note(db, case_id, "11. Who decides", RULE, f"{pounds(total(case['decision']))} in total. "
                                 + (f"With what was agreed before: {pounds(self.with_before(case))}. " if Decimal(case["paid_before"]) else "")
                                 + (problem or f"Must approve: {', '.join(self.names[n] for n in names)}"))

    # The approver

    def approved(self, case):
        """Who approved the version that is there now."""
        with closing(self.cases._open()) as db:
            return [row["name"] for row in db.execute(
                "SELECT name FROM choices WHERE complaint = ? AND version = ? AND choice = 'Approve' ORDER BY id", [case["id"], case["version"]])]

    def approvers(self, case):
        """Gives (everyone who must approve, problem). Worked out again each time, so it follows who is away today."""
        away = self.away() - set(self.approved(case))
        return approval.approvers(self.with_before(case), case["handler"], case["involved"], away)

    @staticmethod
    def with_before(case):
        """A second payment counts together with the first, so that two small payments cannot pass by a more senior approver."""
        now = total(case["decision"])
        return now + Decimal(case["paid_before"]) if now else now

    def waits_for(self, case):
        """Gives (who still must approve, problem)."""
        if case["status"] != WAITING:
            return [], ""
        names, problem = self.approvers(case)
        done = self.approved(case)
        return [name for name in names if name not in done], problem

    def waiting(self, name):
        return [case for case in self.cases.complaints() if name in self.waits_for(case)[0]]

    def problems(self):
        """The cases that nobody can approve now, for the Complaints Manager: [(case, why)]."""
        return [(case, problem) for case in self.cases.complaints() for problem in {self.waits_for(case)[1], self.delay_waits_for(case)[1]} if problem]

    def decide(self, case_id, version, choice, reason, account):
        with self.cases.lock:
            case, step = self._case(case_id), "11. Who decides"
            if account["name"] == case["handler"]:
                self._refuse(case_id, step, account, OWN_CASE)
            waits_for, _ = self.waits_for(case)
            if account["name"] not in waits_for:
                self._refuse(case_id, step, account, NOT_YOURS)
            if version != case["version"]:
                raise NotPossible("This complaint has changed since you opened it. Please read it again before you decide.")
            if choice not in ("Approve", "Send back"):
                raise NotPossible("Please choose Approve or Send back.")
            if choice == "Send back" and not reason.strip():
                raise NotPossible("Please write why you send it back.")
            with closing(self.cases._open()) as db, db:
                db.execute("INSERT INTO choices (complaint, version, name, choice, reason, time) VALUES (?, ?, ?, ?, ?, ?)",
                           [case_id, version, account["name"], choice, reason.strip(), self._now()])
                because = f", because: {reason.strip()}" if reason.strip() else ""
                self.cases._note(db, case_id, step, account["person"], f"{'Approved' if choice == 'Approve' else 'Sent back'} version {version}{because}")
                if choice == "Send back":
                    self.cases._save(db, case_id, status=SENT_BACK)
                    self.cases.sent_back(db, case, reason.strip())
                elif waits_for == [account["name"]]:
                    self.cases._save(db, case_id, status=CLOSED)
                    self.cases._note(db, case_id, step, RULE, CLOSED)
                    if total(case["decision"]):
                        self.cases._note(db, case_id, "10. Payment", RULE, f"{pounds(total(case['decision']))}: {TO_PAY}")
            self.cases._send_waiting()

    # Who is away

    def away(self):
        return {name for name, row in self.away_list().items() if row["away"]}

    def away_list(self):
        """The last entry for each approver: who marked it, and when."""
        with closing(self.cases._open()) as db:
            return {row["name"]: dict(row) for row in db.execute("SELECT * FROM away ORDER BY id")}

    def mark_away(self, name, away, account):
        """An approver does it for themselves. The Complaints Manager can do it for each of them."""
        if name not in APPROVERS or account["name"] not in (name, approval.MANAGER):
            raise NotPossible("You can mark only yourself as away.")
        with self.cases.lock:
            if (name in self.away()) == away:
                return
            with closing(self.cases._open()) as db, db:
                db.execute("INSERT INTO away (name, away, marked_by, time) VALUES (?, ?, ?, ?)", [name, away, account["person"], self._now()])
                self.cases._note(db, None, "11. Who decides", account["person"], f"{self.names[name]} is {'away' if away else 'back'}")

    # For the page

    def history(self, case_id):
        """Every change by the handler and every choice by an approver, the oldest first."""
        with closing(self.cases._open()) as db:
            return ([dict(row) for row in db.execute("SELECT * FROM changes WHERE complaint = ? ORDER BY id", [case_id])],
                    [dict(row) for row in db.execute("SELECT * FROM choices WHERE complaint = ? ORDER BY id", [case_id])])

    def must_act(self, case):
        if case["status"] in DONE:
            return self.names[approval.MANAGER] if self.cases.must_check(case) else "Nobody"
        if case["status"] == WAITING:
            names, problem = self.waits_for(case)
            return "Nobody can approve it now" if problem else ", ".join(self.names[n] for n in names)
        return self.names[case["handler"] or approval.MANAGER]

    def next_step(self, case):
        """The one thing to do next, from fixed rules."""
        handler, now = self.names.get(case["handler"]), case["decision"]
        if case["status"] in DONE:
            return "Give the closed complaint its second check." if self.cases.must_check(case) else "Nothing. This complaint is closed."
        if case["is_complaint"] is None:
            return "Wait. The agent is still reading this message."
        if not case["client"]:
            return "Choose the client."
        if OTHER_ADDRESS in case["check_first"]:
            return "Check who wrote this, and send the acknowledgement."
        if waits_for := self.delay_waits_for(case)[0]:
            return f"{self.names[waits_for[0]]} approves the letter that explains the delay."
        if case["status"] == WAITING:
            waits_for, problem = self.waits_for(case)
            return "Find another approver. Nobody can approve it now." if problem else f"{' and '.join(self.names[n] for n in waits_for)} must approve it or send it back."
        if not handler:
            return "Choose a handler."
        if not now:
            return f"{handler} decides on the outcome and the payment."
        if case["drafting"] or not now["letter"]:
            return "Wait. The agent is writing the letter."
        if case["status"] == SENT_BACK:
            return f"{handler} reads why it was sent back, corrects it, and sends it again."
        return f"{handler} completes the letter." if Letters.problems(self.check_letter(case)) else f"{handler} sends it for approval."

    def may_open(self, name, case):
        """The Complaints Manager, the handler, and an approver of this complaint."""
        return (name in (approval.MANAGER, case["handler"]) or name in self.waits_for(case)[0] or name in self.delay_waits_for(case)[0]
                or any(row["name"] == name for row in self.history(case["id"])[1]))
