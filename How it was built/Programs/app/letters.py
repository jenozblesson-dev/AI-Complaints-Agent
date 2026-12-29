"""The final letter to the client: the draft, and the checks before anyone may approve it.

The AI model writes one part only: what happened, and our reasons. Fixed wording does the rest, so the decision, the amounts and
the way to the Ombudsman never depend on the model. Then fixed rules compare every name, date and amount with the evidence.
"""
import re
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path

from app.clients import MONTHS
from app.dates import in_words
from app.history import pounds
from app.simple import LATE
from app.suggest import ACCEPT, OFFER, REJECT

FOLDER = Path(__file__).resolve().parent.parent / "letters"
LEAFLET = "The Financial Ombudsman Service.txt"
OMBUDSMAN, PENSIONS = "www.financial-ombudsman.org.uk", "www.pensions-ombudsman.org.uk"
HAPPENED, PUT_RIGHT = "What happened", "What we will do"
WRITE_HERE = "[Write here what happened, and why we decided this.]"
DECISIONS = {ACCEPT: "We accept your complaint.", OFFER: "We are making you an offer, without accepting your complaint.",
             REJECT: "We do not accept your complaint."}
SAYS = {ACCEPT: r"\bwe accept your complaint\b", OFFER: r"\bwithout accepting your complaint\b", REJECT: r"\b(do not|don't|cannot) accept your complaint\b"
                                                                                                    r"|\breject your complaint\b"}
# {(sheet, is it still open?): how the sentence about the days starts}
WHAT_TOOK_TIME = {
    ("Withdrawals", False): "We paid the money {counted} after you asked for it.",
    ("Withdrawals", True): "You asked for the money {counted} ago, and we have not paid it yet.",
    ("Transfers", False): "The transfer took {counted}.", ("Transfers", True): "The transfer started {counted} ago, and it is not finished yet.",
    ("Address changes", False): "We changed the address {counted} after you told us.",
    ("Address changes", True): "You told us the new address {counted} ago, and we have not changed it yet.",
    ("Contacts", False): "We answered your message {counted} after you sent it.",
    ("Contacts", True): "You sent the message {counted} ago, and we have not answered it yet."}
WAITING = "Your payment has not been made yet, and we are sorry for the wait."

# What a client may never read, because it would tell them about a money laundering check (documents 16 and 20)
NEVER = re.compile(r"launder\w*|\b(aml|mlro|peps?)\b|reporting officer|suspicio\w*|\bsanctions?\b|\bscreening\b|politically exposed|financial crime"
                   r"|terroris\w*|source of (wealth|funds|the money)|risk (rating|score)|due diligence|national crime agency", re.IGNORECASE)
# About a payment on hold, also nothing that hints at a reason
ABOUT_A_HOLD = re.compile(r"\bon hold\b|\bheld\b|\bcheck(s|ed|ing)?\b|investigat\w*|\bcompliance\b|\b(can.?t|cannot|not allowed to|not able to|unable to)"
                          r" (say|tell|explain|share|give)\b", re.IGNORECASE)
OUR_CODES = re.compile(r"\b[A-Z]\d{3}\b|\bD\d{2}-\d+\b|\bdocument \d+\b", re.IGNORECASE)
# What the model does not get, so that it cannot copy it: client IDs, record numbers, and where a rule comes from
INSIDE = re.compile(r"\s*\(FW\d{4}\)|\s*\bFW\d{4}\b|\s*\(Document \d+[^)]*\)|\s*\bDocument \d+[^.]*, version \d+[^.]*\.?|\b(Contact )?[A-Z]\d{3}: |\s*\b[A-Z]\d{3}\b")

COUNTED = re.compile(r": \d+ working days(?: used)?, and \d+ allowed|, and one is due every \d+ working days|\b\d+ more working days are allowed\.?")
WORKING_DAYS = re.compile(r"\bworking days?\b", re.IGNORECASE)
ADDRESS = re.compile(r"\b\d+[A-Za-z]? [A-Z][\w' ]+(?:, [A-Z][\w']+(?: [A-Z][\w']+)*)+")
MONTH = "|".join(f"{m}|{m[:3]}" for m in MONTHS)
DAY_FIRST = re.compile(rf"\b((?:\d{{1,2}}(?:st|nd|rd|th)?(?:, and | and |, ))*\d{{1,2}})(?:st|nd|rd|th)?(?: of)? ({MONTH})\b\.?(?:,? (\d{{4}}))?", re.IGNORECASE)
MONTH_FIRST = re.compile(rf"\b({MONTH}) (\d{{1,2}})(?:st|nd|rd|th)?\b(?:,? (\d{{4}}))?", re.IGNORECASE)
IN_NUMBERS = re.compile(r"\b(?:(\d{4})-(\d{1,2})-(\d{1,2})|(\d{1,2})[/.](\d{1,2})[/.](\d{4}|\d{2}))\b")
ONLY_MONTH = re.compile(rf"\b({'|'.join(m.capitalize() for m in MONTHS)})\b(?: (\d{{4}}))?")
WEEKDAYS = "Monday Tuesday Wednesday Thursday Friday Saturday Sunday".split()
AMOUNT = re.compile(r"£ ?(\d[\d,]*(?:\.\d+)?)|\b(\d[\d,]*(?:\.\d+)?)[ -]?(?:pounds?|GBP|quid)\b", re.IGNORECASE)
NUMBER = re.compile(r"(?<![\w.,:-])(\d[\d,]*(?:\.\d+)?)(?![\d:]|[A-Za-z]*\d)")
IN_LETTERS = re.compile(r"\b(one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|twenty|thirty|forty|fifty|sixty|seventy|eighty|ninety|hundred"
                        r"|thousand)[ -]pounds?\b", re.IGNORECASE)
PAYING = re.compile(r"\bwe('ll| will| shall)( also)? (pay|refund|return|give|put back|send)\b|\bwe (offer|are offering)\b|^- ", re.IGNORECASE)
ORDINARY = set("customer services team payments fernhaven wealth financial pensions ombudsman service the i".split()) | set(MONTHS)


def _number(text):
    return Decimal(text.replace(",", "").rstrip("."))


def _dates(text, around):
    """Takes the dates out of a text. Gives ([(as written, date)], the text without them). Without a year, it is the last such day
    before `around`, the day after the latest thing that can be in the evidence."""
    found = []

    def keep(written, day, month, year):
        try:
            if year:
                year = int(year) + (2000 if int(year) < 100 else 0)
                found.append((written, date(year, month, int(day))))
            else:
                this = date(around.year, month, int(day))
                found.append((written, this if this <= around else this.replace(year=around.year - 1)))
        except ValueError:  # 31 November
            found.append((written, None))

    def number_of(name):
        return next(n for n, month in enumerate(MONTHS, 1) if month.startswith(name.lower()[:3]))

    def day_first(match):
        for day in re.findall(r"\d{1,2}", match[1]):
            keep(match[0].strip(), day, number_of(match[2]), match[3])
        return " "

    def month_first(match):
        keep(match[0], match[2], number_of(match[1]), match[3])
        return " "

    def in_numbers(match):
        year, month, day = (match[1], match[2], match[3]) if match[1] else (match[6], match[5], match[4])
        if 1 <= int(month) <= 12:
            keep(match[0], day, int(month), year)
        else:
            found.append((match[0], None))
        return " "

    for pattern, action in ((IN_NUMBERS, in_numbers), (DAY_FIRST, day_first), (MONTH_FIRST, month_first)):
        text = pattern.sub(action, text)
    return found, text


def _amounts(text):
    return [(match[0].strip(), _number(match[1] or match[2])) for match in AMOUNT.finditer(text)]


def _words(text):
    return set(re.findall(r"[^\W\d_]+", text.lower().replace("'s", "").replace("’s", "")))


class Letters:
    def __init__(self, clients, history):
        self.clients, self.history = clients, history
        self.surnames = {i: {p["Full name"].split()[-1] for p in c["People"]} for i, c in clients.by_id.items()}

    # Writing

    def write(self, model, case, messages):
        """The draft. `messages` is everything the client wrote. When the model cannot do its part, a person writes it."""
        if self._on_hold(case):
            return self.build(case, WAITING), "Fixed wording, because a payment is on hold"
        client, decision = self.clients.by_id[case["client"]], case["decision"]
        records = [f"{in_words(s.day)}: " + ". ".join([s.what, *(n for n in s.notes if not n.startswith(("Two documents", "A person"))), *s.mistakes])
                   for s in self._steps(case)]
        found = case["suggestion"] or {}
        reasons = [r["text"] for r in found.get("reasons", [])] if found.get("outcome") == decision["outcome"] else []
        if decision.get("outcome_reason"):
            reasons.append(decision["outcome_reason"])

        days = self._days(case)
        records, reasons = ([self._to_the_client(INSIDE.sub("", COUNTED.sub("", line) if days else line)) for line in lines] for lines in (records, reasons))

        def problem(text):
            wrong = self._not_in_evidence(case, messages, text) + self._not_allowed(case, text)
            if wrong:
                return f"These may not be in the letter: {'; '.join(wrong)}. Use only what is in the records and the message."
            if PAYING.search(text) or re.search(r"\bombudsman\b|\bdear\b", text, re.IGNORECASE):
                return "Write only what happened and why. Leave out any payment that we will make, the Ombudsman and the greeting."
            if days and WORKING_DAYS.search(text):
                return "Leave out the number of working days. We add that sentence ourselves."
            if re.search(r"\bthe client\b", text, re.IGNORECASE):
                return 'Write to the client as "you".'
            return "" if len(text.split()) >= 8 else "Please write two to five sentences."

        story, full = model.letter(messages, DECISIONS[decision["outcome"]], records, reasons, self._is_person(client), problem)
        return self.build(case, f"{story} {days}".strip()), full

    @staticmethod
    def _to_the_client(line):
        """The model copies the words that it gets, so our own records already speak to the client."""
        line = re.sub(r"\bfor this client\b", "for you", line)
        line = re.sub(r"\b(from|to) client\b", r"\1 you", line)
        return re.sub(r"\b([Tt])he client\b", lambda m: "You" if m[1] == "T" else "you", line)

    def _days(self, case):
        """The sentences about working days. The model mixed up the days used, the days allowed and the days late, so fixed rules write them."""
        said = []
        for step in self._steps(case):
            if not step.allowed or step.used is None or not (step.mistakes or case.get("kind") == LATE):
                continue
            end = next((said for start, said in WHAT_TOOK_TIME.items() if step.sheet == start[0] and step.still_waiting == start[1]), "")
            if not end:
                continue
            counted = f"{step.used} working day{'' if step.used == 1 else 's'}"
            allowed = f"{step.allowed} working day{'' if step.allowed == 1 else 's'}"
            late = step.used - step.allowed
            if late <= 0 and step.mistakes:
                continue  # it was on time but, for example, too little was paid, so "on time" would mislead
            more = next((f", with {n[1]} of them to check a new bank account" for note in step.notes if (n := re.search(r"(\d+) more working days", note))), "")
            said.append(end.format(counted=counted) + f" We allow {allowed} for this{more}. "
                        + (f"So it is {late} working day{'' if late == 1 else 's'} late." if late > 0 else "So it was on time."))
        return " ".join(said)

    def build(self, case, story, automatic=""):
        """The whole letter around the part that says what happened. `automatic` is the part that a simple case adds."""
        client, decision = self.clients.by_id[case["client"]], case["decision"]
        if decision.get("happy"):
            return self._fixed("short", case, happy_day=in_words(date.fromisoformat(decision["happy"]["day"])),
                               right=self._put_right(case), limit=self._time_limit(case))
        again = bool(case.get("first_response"))
        opening = (f"We have looked again at your complaint of {in_words(case['arrived'].date())}. This is our new final response. " if again
                   else f"This is our final response to your complaint of {in_words(case['arrived'].date())}. ")
        return f"""Dear {client["Main contact"]},

{opening}Its number is {case["number"]}.

Our decision
{DECISIONS[decision["outcome"]]}

{HAPPENED}
{story.strip()}

{PUT_RIGHT}
{self._put_right(case)}{automatic and f"{chr(10) * 2}{automatic}"}

If you are still unhappy
You can ask the Financial Ombudsman Service to look at your complaint. It is independent and free for you. Its website is {OMBUDSMAN}, and its leaflet is attached to this email.

{self._time_limit(case)}{self._pension(case)}

Customer Services
Fernhaven Wealth

Made-up company and data. Personal project."""

    def delay(self, case, reason):
        """The fixed letter for 8 weeks without a final response. The person who approves it picks the reason from a fixed list."""
        return self._fixed("delay", case, reason=reason, final_day=in_words(case["final_response_by"]))

    def _fixed(self, name, case, **parts):
        return (FOLDER / f"{name}.txt").read_text(encoding="utf-8").strip().format(
            contact=self.clients.by_id[case["client"]]["Main contact"], number=case["number"], arrived=in_words(case["arrived"].date()),
            ombudsman=OMBUDSMAN, pension=self._pension(case), **parts)

    def _pension(self, case):
        return (f"\n\nYour complaint is about a pension, so you can also contact The Pensions Ombudsman: {PENSIONS}" if self._about_a_pension(case) else "")

    @staticmethod
    def _time_limit(case):
        """The 6 months count from the first letter that closed the complaint, also after it was opened again."""
        first = case.get("first_response")
        start = f"{in_words(first)}, when we sent you our first answer" if first else "the date of this email"
        return (f"You need to contact it within 6 months of {start}. If you contact it after that time limit, it will not have our permission "
                "to look at your complaint, and it can do so only in very limited cases.")

    def _put_right(self, case):
        """The payment, or why there is none."""
        client, decision, before = self.clients.by_id[case["client"]], case["decision"], Decimal(case.get("paid_before") or 0)
        lost, interest, upset = (Decimal(decision[part]) for part in ("lost", "interest", "upset"))
        lines = [f"- {pounds(amount)} {what}" for amount, what in (
            (lost, "to put back what our mistake cost you" if decision["outcome"] == ACCEPT else "for the money that you lost"),
            (interest, "in interest, for the days that you were without the money"),
            (upset, "for the upset and trouble" if self._is_person(client) else "for your time and trouble")) if amount]
        total, outcome = lost + interest + upset, decision["outcome"]
        if total:
            pay = "We offer to pay you" if outcome == OFFER and not decision.get("happy") else "We will pay you"
            right = f"{pay} {pounds(total)} in total:\n" + "\n".join(lines)
        else:
            right = {ACCEPT: "We are sorry for our mistake. We are not offering a payment.", OFFER: "We offer you our apology.",
                     REJECT: "We found no mistake, so there is nothing to put right and no payment."}[outcome]
        if total and outcome == ACCEPT:
            right = f"We are sorry for our mistake. {right}"
        if before:
            agreed = f"We already agreed to pay you {pounds(before)}"
            right = f"{right}\n\n{agreed}. The payment above comes on top of that." if total else f"{agreed}. We are not offering more than that."
        return right

    # Checking

    def check(self, case, messages, letter):
        """Gives {"parts": [(part of document 13, is it there)], "evidence": [not in the evidence], "words": [may not be said]}."""
        decision, low = case["decision"], letter.lower()
        total = sum(Decimal(decision[part]) for part in ("lost", "interest", "upset"))
        story = re.search(rf"^{HAPPENED}\s*\n(.*?)(?=^{PUT_RIGHT}\s*$|\Z)", letter, re.MULTILINE | re.DOTALL)
        right = re.search(rf"^{PUT_RIGHT}\s*\n(.*?)(?=^(?:How we decided|If you are still unhappy|If you are unhappy later)\s*$|\Z)", letter, re.MULTILINE | re.DOTALL)
        says = [outcome for outcome, words in SAYS.items() if re.search(words, letter, re.IGNORECASE)]
        ombudsman = [("That the client can go to the Financial Ombudsman Service", "financial ombudsman service" in low),
                     ("The Ombudsman's website address", OMBUDSMAN.removeprefix("www.") in low)]
        limits = [("If we agree to the Ombudsman looking at it outside the time limits", "time limit" in low and "permission" in low)]
        pays = (f'What we will do to put things right, under "{PUT_RIGHT}"' + (f", with the total of {pounds(total)}" if total else ""),
                bool(right) and bool(right[1].strip()) and (not total or total in [a for _, a in _amounts(right[1])]))
        parts = [("That we see the complaint as resolved, because the client is happy", "happy" in low and "resolved" in low), pays, *ombudsman,
                 *limits] if decision.get("happy") else [("If we accept the complaint, offer something without accepting it, or reject it", says == [decision["outcome"]]),
                 (f'The reasons, under "{HAPPENED}"', bool(story) and len(story[1].split()) >= 8 and "[" not in story[1]),
                 pays, *ombudsman, ("The Ombudsman's leaflet", "leaflet" in low), *limits]
        if self._about_a_pension(case):
            parts.append(("The Pensions Ombudsman, because it is about a pension", "pensions ombudsman" in low))
        return {"parts": parts, "evidence": self._not_in_evidence(case, messages, letter) + self._wrong_payment(case, letter),
                "words": self._not_allowed(case, letter)}

    @staticmethod
    def problems(checked):
        """The checks in one line, for the handler. Empty when the letter may go for approval."""
        missing = [part for part, there in checked["parts"] if not there]
        return " ".join(f"{what}: {'; '.join(found)}." for what, found in (
            ("Missing", missing), ("Not in the evidence", checked["evidence"]), ("May not be in a letter", checked["words"])) if found)

    def _wrong_payment(self, case, letter):
        """A promise to pay names only the amounts that the handler decided."""
        right = {Decimal(case["decision"][part]) for part in ("lost", "interest", "upset")}
        right.add(sum(Decimal(case["decision"][part]) for part in ("lost", "interest", "upset")))
        return [f"a payment of {written}" for part in re.split(r"(?<=[.!?:])\s|\n", letter) if PAYING.search(part)
                for written, amount in _amounts(part) if amount not in right]

    def _not_in_evidence(self, case, messages, text):
        evidence, days = self._evidence(case, messages)
        around = max([self.history.today, *days])
        known_dates, rest = _dates(evidence, around)
        days |= {day for _, day in known_dates if day}
        numbers = {_number(n) for n in NUMBER.findall(rest)} | {a for _, a in _amounts(evidence)}
        amounts = {a for _, a in _amounts(evidence)}
        wrong = [f"{found} (another client)" for found in re.findall(r"\bFW\d{4}\b", text, re.IGNORECASE) if found.upper() != case["client"]]
        wrong += [found for found in re.findall(r"\bCMP-\d+\b", text) if found != case["number"]]
        text = re.sub(r"\b(FW|CMP-)\d+\b", " ", text)

        written, left = _dates(text, around)
        wrong += [words for words, day in written if day not in days]
        for match in ONLY_MONTH.finditer(left):
            if not any(d.month == MONTHS.index(match[1].lower()) + 1 and (not match[2] or d.year == int(match[2])) for d in days):
                wrong.append(match[0])
        wrong += [day for day in WEEKDAYS if re.search(rf"\b{day}s?\b", left) and day.lower() not in evidence.lower()
                  and not any(d.weekday() == WEEKDAYS.index(day) for d in days)]
        wrong += [match[0] for match in IN_LETTERS.finditer(left)]
        wrong += [words for words, amount in _amounts(left) if amount not in amounts]
        left = ONLY_MONTH.sub(" ", AMOUNT.sub(" ", left))
        wrong += [n for n in NUMBER.findall(left) if _number(n) not in numbers]
        wrong += [time for time in re.findall(r"\b\d{1,2}:\d{2}\b", left) if time not in evidence]
        return list(dict.fromkeys(wrong + self._names(case, evidence, left)))

    def _names(self, case, evidence, text):
        """Capital letters inside a sentence show a name. It must be in the evidence, and never the name of another client."""
        known = _words(evidence) | ORDINARY | {day.lower() for day in WEEKDAYS} | {f"{day.lower()}s" for day in WEEKDAYS}
        inside = re.findall(r"(?<=[\w,;)\"'’] )[\"'(]?([A-Z][^\W\d_]+)", text)
        wrong = [word for word in inside if word.lower() not in known]
        own = _words(" ".join([str(self.clients.by_id[case["client"]].get(k, "")) for k in ("Client name", "Main contact")]
                              + [p["Full name"] for p in self.clients.by_id[case["client"]]["People"]]))
        others = {name for i, names in self.surnames.items() if i != case["client"] for name in names if name.lower() not in own}
        # A place can have the same name as another client: "Marlow Sands" in an address of this client's own records
        places = {place for match in ADDRESS.finditer(self._own_records(case)) for place in match[0].split(", ")[1:]}
        for place in places:
            text = re.sub(rf"\b{re.escape(place)}\b", " ", text)
        return wrong + [f"{name} (another client)" for name in sorted(others) if re.search(rf"\b{re.escape(name)}\b", text)]

    def _own_records(self, case):
        return "\n".join([s.line for s in self.history.timeline(case["client"])] + [str(p["Address"]) for p in self.clients.by_id[case["client"]]["People"]])

    def _not_allowed(self, case, text):
        wrong = [match[0] for match in NEVER.finditer(text)] + [f"{match[0]} (our own number)" for match in OUR_CODES.finditer(text)]
        if self._on_hold(case):
            wrong += [match[0] for match in ABOUT_A_HOLD.finditer(text)]
        return list(dict.fromkeys(wrong))

    def _evidence(self, case, messages):
        """Everything a letter may use: what the client wrote, our records with the rules, the decision, and the fixed wording."""
        client, found = self.clients.by_id[case["client"]], case["suggestion"] or {}
        steps = self.history.timeline(case["client"])
        lines = [case["sender_name"], messages, client["Client name"], client["Main contact"], client["Product"], self.build(case, "")]
        lines += [p["Full name"] for p in client["People"]]
        lines += [part for s in steps for part in (s.what, s.line, s.rule, *s.mistakes, *s.notes, f"{s.used} {s.allowed} {(s.used or 0) - (s.allowed or 0)}")]
        lines += [part for r in found.get("reasons", []) for part in (r["rule"], r["line"])]
        days = {s.day for s in steps} | {case["arrived"].date()} | {m.last for s in steps for m in s.money}
        return "\n".join(str(line) for line in lines if line), {d.date() if isinstance(d, datetime) else d for d in days}

    # What the complaint is about

    def _steps(self, case):
        picked = (case["suggestion"] or {}).get("records", [])
        return [step for step in self.history.timeline(case["client"]) if step.id in picked]

    def _on_hold(self, case):
        return any(step.on_hold for step in self.history.timeline(case["client"]))

    def _about_a_pension(self, case):
        return "Pension" in str(self.clients.by_id[case["client"]]["Product"]) or any(
            step.sheet == "Transfers" or "Pension" in step.what for step in self._steps(case))

    @staticmethod
    def _is_person(client):
        return client["Client type"] not in ("Company", "Trust")
