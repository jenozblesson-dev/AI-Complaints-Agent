"""What happened to a client, compared with the company's rules, and the money that a mistake cost.

Only fixed rules are used here, no AI model. The numbers come from rules.json and base-rates.xlsx. The code finds every
mistake that dates and amounts can show. It does not decide which one a complaint is about.
"""
import re
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal

import openpyxl

from app.dates import RULES, SOURCES, add_working_days, in_words, working_days_used

FILE = "client-history.xlsx"
SHEETS = ["Contacts", "Withdrawals", "Transfers", "Charges", "Address changes", "Earlier complaints"]
ON_HOLD = ("This payment is on hold. The reason is not shown here. Do not mention it to the client. Ask the Money Laundering "
           "Reporting Officer by phone before you write.")
ALLOWED = RULES["days_allowed"]
STANDARDS = {"Stocks and Shares ISA": "Pay an ISA withdrawal", "Investment Account": "Pay an Investment Account withdrawal",
             "Personal Pension": "Pay a pension withdrawal", "Transfers": "Transfer a pension in or out",
             "Address changes": "Change an address", "Contacts": "Reply to an email or secure message"}
NEEDS_PAPER = re.compile(r"large print|braille|cannot (read|see)|can.?t (read|see)|eyesight|\bsighted\b|\bblind\b", re.IGNORECASE)
NEW_ACCOUNT = re.compile(r"new bank (account|details)|bank details (are|were|have) (new|changed)", re.IGNORECASE)
IN_WRITING = ("Email", "Secure message")
SAME_DAY, PAPER = "Same-day payment", "Paper statements"


@dataclass
class Money:
    """An amount to put back (lost) or only to pay interest on, with the days that count."""
    why: str
    amount: Decimal
    lost: bool
    first: date
    last: date
    interest: Decimal = Decimal(0)
    working: str = ""


@dataclass
class Step:
    """One line of the timeline."""
    id: str
    sheet: str
    day: date
    what: str
    used: int | None = None
    allowed: int | None = None
    rule: str = ""
    mistakes: list = field(default_factory=list)
    money: list = field(default_factory=list)
    notes: list = field(default_factory=list)
    on_hold: bool = False
    still_open: bool = False     # a mistake that is not put right yet
    still_waiting: bool = False  # it has no end date, so the days count to today
    amount: float = 0   # what was asked for or charged
    line: str = ""      # the row in the history, word for word
    standard: str = ""  # the matching task in document 15
    rules: dict = field(default_factory=dict)  # {mistake: its rule, or "" for none}, where it is not the rule of this record


def source(name):
    rule = SOURCES[name]
    return f"Document {rule['document']}, version {rule['version']}, {rule['section']}" if rule["document"][0].isdigit() \
        else f"{rule['document']}, version {rule['version']}, {rule['section']}"


def pounds(amount):
    """12,000 pounds without pence, and 23.78 pounds with them."""
    amount = Decimal(str(amount))
    return f"{amount:,.0f} pounds" if amount == amount.to_integral_value() else f"{amount:,.2f} pounds"


def charge_list(rules):
    """What each service costs, from the lines of document 07: {service: pounds}."""
    lines = [line.split(" | ") for where, line in rules.values() if where.startswith("Document 07")]
    return {service: Decimal(cost) for service, cost, *_ in lines}


def service_of(service, client_type):
    """The line of document 07 that a charge in the history belongs to. Opening an account is free, except an Investment Account for a
    company or a trust."""
    if service.startswith("Opening"):
        pays = "Investment" in service and client_type in ("Company", "Trust")
        return "Opening an Investment Account for a company or trust" if pays else "Opening a pension, ISA or individual or joint Investment Account"
    for start, line in (("Transfer", "Transfer in or out"), ("Withdrawal", "Normal withdrawal"), ("Copy of", "Copy of an old statement")):
        if service.startswith(start):
            return line
    return service


def _is_on_hold(row):
    return "on hold" in (row["Status"] or "").lower()


def _rows(book, sheet):
    heading, *rows = book[sheet].iter_rows(values_only=True)
    clean = [[cell.date() if isinstance(cell, datetime) else cell for cell in row] for row in rows if row[0]]
    return [dict(zip(heading, row)) for row in clean]


class History:
    def __init__(self, history, base_rates, today, charges=None, client_types=None):
        """`charges` is the list of document 07, and `client_types` is {client ID: type}. Without them, no charge is compared with document 07."""
        self.today, self.charges, self.client_types = today, charges or {}, client_types or {}
        book = openpyxl.load_workbook(history, data_only=True)
        self.sheets = {sheet: _rows(book, sheet) for sheet in SHEETS}
        self.rates = sorted((row["From"], Decimal(str(row["Base rate (%)"])))
                            for row in _rows(openpyxl.load_workbook(base_rates, data_only=True), "Rates"))

    def interest(self, amount, first, last):
        """Simple interest at the average base rate plus 1, with the first and last day included. Also gives the working."""
        if first < self.rates[0][0]:
            raise ValueError(f"base-rates.xlsx has no rate for {in_words(first)}")
        days = [first + timedelta(n) for n in range((last - first).days + 1)]
        if not days:
            return Decimal(0), "No days without the money"
        total = sum(max(r for r in self.rates if r[0] <= day)[1] for day in days)
        rate = total / len(days) + RULES["interest_above_base_rate"]
        interest = (Decimal(str(amount)) * rate * len(days) / 36500).quantize(Decimal("0.01"), ROUND_HALF_UP)
        return interest, (f"{pounds(amount)} x {round(rate, 4).normalize():f}% x {len(days)} days / 365 = {interest} pounds "
                          f"({in_words(first)} to {in_words(last)})")

    def _money(self, why, amount, lost, first, last):
        interest, working = self.interest(amount, first, last)
        return Money(why, Decimal(str(amount)), lost, first, last, interest, working)

    def timeline(self, client_id):
        """Everything on record for the client, oldest first."""
        own = {sheet: [row for row in rows if row["Client ID"] == client_id] for sheet, rows in self.sheets.items()}
        steps = [self._contact(row, own["Contacts"]) for row in own["Contacts"]]
        steps += [self._withdrawal(row) for row in own["Withdrawals"]]
        steps += [self._transfer(row) for row in own["Transfers"]]
        steps += [self._charge(row, own) for row in own["Charges"]]
        steps += [self._address(row) for row in own["Address changes"]]
        steps += [Step(row["Earlier ID"], "Earlier complaints", row["Date received"],
                       f"Earlier complaint: {row['Type']}. Closed on {in_words(row['Date closed'])}")
                  for row in own["Earlier complaints"]]
        lines = {next(iter(row.values())): "; ".join(f"{name}: {in_words(cell) if isinstance(cell, date) else cell}"
                                                     for name, cell in row.items() if cell is not None)
                 for rows in own.values() for row in rows}
        for step in steps:
            step.line = lines[step.id]
        return sorted(steps, key=lambda step: (step.day, step.id))

    def _timed(self, step, start, end, allowed, rule, late):
        """Counts the working days. If it is not finished, it counts to today."""
        step.used, step.allowed, step.rule = working_days_used(start, end or self.today), allowed, source(rule)
        step.still_waiting = not end
        step.standard = step.standard or STANDARDS[step.sheet]
        if step.used > allowed:
            step.mistakes.append(f"{late}: {step.used} working days, and {allowed} allowed")
            step.still_open = not end
        return step.used > allowed

    def _withdrawal(self, row):
        asked, paid, amount, product = (row[k] for k in ("Date asked", "Date paid", "Amount asked for (pounds)", "Product"))
        ending = f"{pounds(row['Amount paid (pounds)'])} paid on {in_words(paid)}" if paid else row["Status"].lower()
        step = Step(row["Withdrawal ID"], "Withdrawals", asked, f"Asked for {pounds(amount)} from the {product}: {ending}", amount=amount)
        if _is_on_hold(row):  # no offer is worked out, and no day is counted
            return self._hold(step)
        allowed = ALLOWED[product]
        if NEW_ACCOUNT.search(row["Note"] or ""):
            allowed += RULES["extra_days_new_bank_account"]
            step.notes.append(f"{row['Note']}. {RULES['extra_days_new_bank_account']} more working days are allowed. "
                              f"{source('extra_days_new_bank_account')}")
        elif row["Note"]:
            step.notes.append(row["Note"])
        due, short = add_working_days(asked, allowed), amount - row["Amount paid (pounds)"] if paid else 0
        step.standard = STANDARDS[product]
        late = self._timed(step, asked, paid, allowed, "days_allowed", "Paid late" if paid else "Not paid in time")
        if late:  # a part that was never paid gets its own interest below, so no day counts twice
            step.money.append(self._money("Interest for the late days", amount - max(short, 0), False, due + timedelta(1), paid or self.today))
        if row["Same-day payment?"] == "Yes":
            due = self._same_day(step, row, asked, paid, due)
        if short > 0:
            step.mistakes.append(f"{pounds(short)} too little was paid")
            step.rules[step.mistakes[-1]] = ""  # no document has a rule about this
            step.still_open = True
            step.money.append(self._money("The missing amount", short, True, due + timedelta(1), self.today))
        self._second_approval(step, amount, asked)
        return step

    @staticmethod
    def _hold(step):
        step.on_hold = True
        step.notes.append(ON_HOLD)
        return step

    def _not_the_same_day(self, row):
        """Did a same-day payment fail to arrive the same day? A payment that was asked for today can still arrive."""
        return row["Date paid"] != row["Date asked"] and (row["Date paid"] or self.today) > row["Date asked"]

    def _same_day(self, step, row, asked, paid, due):
        """A same-day payment. The refund of its charge is on the line of the charge. Gives the day on which the money was due."""
        limit = RULES["same_day_payment_approved_before"]
        approved = re.match(r"(\d{1,2}):(\d{2})", str(row["Time approved"]))  # an unknown time is not in time
        in_time = bool(approved) and f"{approved[1]:0>2}:{approved[2]}" < limit
        step.what += f". Same-day payment, approved at {row['Time approved'] or 'an unknown time'}"
        if not step.mistakes:  # later than a normal withdrawal may be, both rules count, and the normal one is shown
            step.rule, step.standard = source("same_day_payment_approved_before"), ""
            step.used, step.allowed = working_days_used(asked, paid or self.today), 0
        if not self._not_the_same_day(row):
            return asked
        step.still_open = not paid
        if in_time:
            step.mistakes.append(f"The same-day payment was approved before {limit} but was not paid the same day")
            step.rules[step.mistakes[-1]] = source("same_day_payment_approved_before")
            return asked
        step.notes.append(f"A same-day payment works only if it is approved before {limit}")
        return due

    @staticmethod
    def _second_approval(step, amount, asked):
        """Between the two limits, document 11 and the newer document 23 give different rules."""
        old, newer = SOURCES["second_approval_above"], SOURCES["second_approval_above_newer"]
        if newer["value"] < amount <= old["value"] and asked >= date.fromisoformat(newer["from"]):
            step.notes.append(f"Two documents give different rules: {old['document']} ({in_words(date.fromisoformat(old['date']))}) "
                              f"asks for a second approval above {pounds(old['value'])}. {newer['document']} "
                              f"({in_words(date.fromisoformat(newer['date']))}) says above {pounds(newer['value'])}. "
                              f"{newer['document']} is newer.")

    def _transfer(self, row):
        start, end = row["Full papers received"], row["Date finished"]
        way = "to us" if row["In or out"] == "In" else "away from us"
        step = Step(row["Transfer ID"], "Transfers", start, f"Transfer of {pounds(row['Amount (pounds)'])} {way}: "
                    + (f"finished on {in_words(end)}" if end else row["Status"].lower()))
        if _is_on_hold(row):
            return self._hold(step)
        if self._timed(step, start, end, ALLOWED["Transfer"], "days_allowed", "Finished late" if end else "Not finished in time"):
            step.notes.append("A person must check if the delay changed the value. There is no fixed rule")
        if row["In or out"] == "Out":
            told, longest = row["Last update sent to client"] or start, RULES["days_between_transfer_updates"]
            if working_days_used(told, end or self.today) > longest:
                step.mistakes.append(f"No update to the client after {in_words(told)}, and one is due every {longest} working "
                                     f"days ({source('days_between_transfer_updates')})")
                step.rules[step.mistakes[-1]] = source("days_between_transfer_updates")
        return step

    def _charge(self, row, own):
        amount, taken, service = row["Amount (pounds)"], row["Date taken"], row["Service"]
        step = Step(row["Charge ID"], "Charges", taken, f"Charge of {pounds(amount)} taken: {service}", amount=amount)
        step.notes += [row["Note"]] if row["Note"] else []
        line = service_of(service, self.client_types.get(row["Client ID"]))
        cost = self.charges.get(line)
        step.standard = line if cost is not None else ""
        back = amount
        if row["Did the client ask for the service?"] != "Yes":
            step.mistakes.append("The client did not ask for this service")
        elif twice := self._taken_twice(row, own):
            step.mistakes.append(f"We took this charge twice: {twice}")
        elif service == SAME_DAY and self._was_for_a_late_payment(row, own):
            step.mistakes.append("The money did not arrive the same day")
        elif service == PAPER:
            for contact in own["Contacts"]:
                if contact["Date"] <= taken and NEEDS_PAPER.search(contact["What was said or sent"]):
                    step.rule = source("free_paper_statements")
                    step.mistakes.append(f'Paper statements are free for this client. Contact {contact["Contact ID"]}: '
                                         f'"{contact["What was said or sent"]}"')
                    break
        if not step.mistakes and self.charges:
            if cost is None:
                step.notes.append("A person must check this charge, because our list of fees has no such service")
            elif line.startswith("Copy of"):  # one charge can be for several statements
                step.notes += ["A person must check for how many old statements this was"] if amount > cost else []
            elif amount > cost:
                back = amount - float(cost)
                step.mistakes.append(f"We took {pounds(amount)}, but " + ("our list of fees says " + (pounds(cost) if cost else "that this is free")))
        if step.mistakes:
            step.money.append(self._money("The charge" if back == amount else "The part of the charge that is too much", back, True, taken, self.today))
        return step

    @staticmethod
    def _taken_twice(row, own):
        """The charge that we took already, or nothing. Document 07 says how often each one may be taken: opening an account once, paper
        statements each year, and a same-day payment once for each payment."""
        order = lambda c: (c["Date taken"], c["Charge ID"])
        before = [c for c in sorted(own["Charges"], key=order) if c["Service"] == row["Service"] and order(c) < order(row)
                  and c["Did the client ask for the service?"] == "Yes"]
        taken = row["Date taken"]
        if row["Service"] == SAME_DAY:
            that_day = [c for c in before if c["Date taken"] == taken]
            payments = [w for w in own["Withdrawals"] if w["Same-day payment?"] == "Yes" and w["Date asked"] == taken]
            before = that_day if len(that_day) >= max(1, len(payments)) else []
        elif row["Service"] == PAPER:
            before = [c for c in before if (c["Date taken"].year + 1, c["Date taken"].month, c["Date taken"].day) > (taken.year, taken.month, taken.day)]
        elif not row["Service"].startswith("Opening"):
            before = [c for c in before if (c["Date taken"], c["Amount (pounds)"], c["Note"]) == (taken, row["Amount (pounds)"], row["Note"])]
        return f"also on {in_words(before[-1]['Date taken'])}" if before else ""

    def _was_for_a_late_payment(self, row, own):
        """With several same-day payments on one day, there is one refund for each payment that failed."""
        payments = [w for w in own["Withdrawals"] if w["Same-day payment?"] == "Yes" and w["Date asked"] == row["Date taken"] and not _is_on_hold(w)]
        same = sorted((c["Charge ID"] for c in own["Charges"] if c["Service"] == SAME_DAY and c["Date taken"] == row["Date taken"]
                       and c["Did the client ask for the service?"] == "Yes"))[:max(1, len(payments))]
        return row["Charge ID"] in same[:sum(map(self._not_the_same_day, payments))]

    def _address(self, row):
        asked, changed = row["Date asked"], row["Date changed"]
        step = Step(row["Change ID"], "Address changes", asked, f"New address given: {row['New address']}. "
                    + (f"Changed on {in_words(changed)}" if changed else "Not changed yet"))
        self._timed(step, asked, changed, ALLOWED["Address change"], "days_allowed", "Changed late" if changed else "Not changed in time")
        return step

    def _contact(self, row, contacts):
        step = Step(row["Contact ID"], "Contacts", row["Date"], f"{row['How']}, {row['Direction'][0].lower()}{row['Direction'][1:]}: "
                    f"{row['What was said or sent']}")
        seconds, promised, made = (row[k] for k in ("Answered after (seconds)", "Call back promised for", "Call back made on"))
        if seconds:
            step.notes.append(f"Answered after {seconds} seconds")
            step.standard = "Answer a phone call"
            if seconds > RULES["seconds_to_answer_a_call"]:
                step.mistakes.append(f"We aim to answer within {RULES['seconds_to_answer_a_call']} seconds "
                                     f"({source('seconds_to_answer_a_call')})")
        if promised and promised < self.today and (not made or made > promised):
            step.mistakes.append(f"The call back promised for {in_words(promised)} was "
                                 + (f"made late, on {in_words(made)}" if made else "not made"))
            step.rules[step.mistakes[-1]] = ""  # our own promise, not a rule in a document
        # The row can also say itself that we answered: "We replied the same day"
        if row["How"] in IN_WRITING and row["Direction"] == "From client" and not re.search(r"\bwe (replied|answered)\b", row["What was said or sent"], re.IGNORECASE):
            answers = [c["Date"] for c in contacts
                       if c["How"] in IN_WRITING and c["Direction"] == "To client" and c["Date"] >= row["Date"]]
            end = min(answers, default=None)
            self._timed(step, row["Date"], end, ALLOWED["Reply to a message"], "days_allowed",
                        "Answered late" if end else "Not answered in time")
        return step
