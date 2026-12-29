"""Simple cases: a complaint that the agent may close by itself, without a payment.

Every condition must be true. If one is false or unknown, a person decides. The fixed rules come first, and the AI model is
asked only when they all agree. The letter uses fixed wording, so no sentence in it comes from the model.
"""
import re
from datetime import date
from decimal import Decimal

from app import reader
from app.clients import plain
from app.dates import in_words
from app.history import SAME_DAY, pounds
from app.suggest import ACCEPT, HAD_A_COST, REJECT, SMALL

LATE, CHARGE = "Late payment or transfer", "Charge"
LEGAL = re.compile(r"\b(solicitors?|lawyers?|barristers?|attorneys?|court|tribunal|small claims|claims company|sue|suing|legal(ly)?|law|ombudsman|regulators?|fca|police|newspapers?|press|trading standards|mp)\b",
                   re.IGNORECASE)
AUTOMATIC = ("How we decided\nThis decision was made automatically, by our computer system. It uses fixed rules and artificial intelligence. If you want a person to look at it "
             "again, reply to this email. Our complaints manager will read your reply.")
CONDITIONS = ("The message matches exactly one client record", "It is about one late payment or one charge, and nothing else",
              "The records are complete, and no two company documents disagree",
              "The fixed rules and the AI model both find no mistake", "The history shows no other problem",
              "No sign of danger, extra support, personal data, legal action or someone else writing",
              "It is the client's first complaint in the last 12 months", "No payment or transfer is on hold")


# Small payments without a person. A fixed limit
MOST_TO_PAY = Decimal(50)
BY_ITSELF = ("How we decided\nThis decision was made automatically, by our computer system. It uses fixed rules and artificial intelligence. No person has "
             "looked at it yet. If you want a person to look at it, or if you think that we owe you more, reply to this email. Our complaints "
             "manager will read your reply.")
ASKS_FOR_MORE = re.compile(r"\b(compensat\w*|upset|distress\w*|stress\w*|inconvenien\w*|trouble|goodwill|damages|my time)\b", re.IGNORECASE)
PAY_CONDITIONS = ("The message matches exactly one client record", "It is about one charge that we took by mistake, and nothing else",
                  "The records are complete, and no two company documents disagree",
                  "The fixed rules and the AI model both find that we made this mistake", "The history shows no other problem",
                  "No sign of danger, extra support, personal data, legal action or someone else writing",
                  "It is the client's first complaint in the last 12 months", "No payment or transfer is on hold",
                  f"The charge and its interest are {MOST_TO_PAY} pounds or less together",
                  "The facts allow no more than an apology for upset, and the client does not ask for more")


def _a_year_before(day):
    return day.replace(year=day.year - 1) if (day.month, day.day) != (2, 29) else date(day.year - 1, 2, 28)


class Simple:
    def __init__(self, clients, suggestions):
        self.clients, self.suggestions, self.history = clients, suggestions, suggestions.history

    def check(self, model, case, text, others):
        """Gives ([[condition, true or false, why not]], the model's own words). `others` are this client's other complaints."""
        client, found = self.clients.by_id[case["client"]], case["suggestion"] or {}
        about = [s for s in self.history.timeline(case["client"]) if s.id in found.get("records", [])]
        main = self._main(case, about)
        why = [self._one_client(case), "" if main else "The agent did not find exactly one record that it is about",
               self._complete(main, about, found) if main else "No single record",
               "" if found.get("outcome") == REJECT and not any(s.mistakes for s in about) else "The agent does not suggest to reject it",
               "; ".join(found.get("others", [])), self._signs(case, client, text), self._earlier(case, others),
               "On hold" if any(s.on_hold for s in self.history.timeline(case["client"])) else ""]
        said = []
        if not any(why):  # the model is asked only when the fixed rules see nothing
            for place, problem, full in self._ask(model, text, main, about):
                said.append(full)
                why[place] = why[place] or problem
        return [[condition, not problem, problem] for condition, problem in zip(CONDITIONS, why)], said

    @staticmethod
    def _one_client(case):
        if case["client_reason"].startswith("Chosen by"):
            return "A person chose the client"
        # An unread attachment, another email address, or an answer that was not clear
        return "The message needs a check by a person first" if case["check_first"] else ""

    @staticmethod
    def _main(case, about):
        """The one record that shows it. With a same-day charge comes the payment that it paid for."""
        late = [s for s in about if s.sheet in ("Withdrawals", "Transfers")]
        charges = [s for s in about if s.sheet == "Charges"]
        if case["kind"] == LATE and len(about) == len(late) == 1:
            return late[0]
        same_day = [s for s in late if "Same-day payment" in s.what]
        if case["kind"] == CHARGE and len(charges) == 1 and len(about) == 1 + len(same_day) and len(same_day) <= 1:
            return charges[0]
        return None

    def _complete(self, main, about, found):
        if main.sheet == "Charges":
            row = next(row for row in self.history.sheets["Charges"] if row["Charge ID"] == main.id)
            if row["Amount (pounds)"] != self.history.charges.get(main.standard):
                return "The charge does not match document 07"
            if row["Did the client ask for the service?"] != "Yes" or not main.notes:
                return "The records do not show how the client asked for it"
            rest = [s for s in about if s is not main]
            if row["Service"] == SAME_DAY and not rest:
                return "The payment that this charge was for is not in the records"
        else:
            rest = [main]
            if main.allowed is None or main.used is None or main.used > main.allowed or not self._ended(main):
                return "The dates do not show that it was on time"
        if any(s.notes for s in rest) or any(line.startswith("Two documents") for line in found.get("attention", [])):
            return "More than one rule is needed"
        return ""

    def _row(self, step):
        name = {"Withdrawals": "Withdrawal ID", "Transfers": "Transfer ID"}[step.sheet]
        return next(row for row in self.history.sheets[step.sheet] if row[name] == step.id)

    def _ended(self, step):
        return self._row(step)["Date paid" if step.sheet == "Withdrawals" else "Date finished"]

    @staticmethod
    def _signs(case, client, text):
        if case["danger"] != "no":
            return "A sign of danger, or not clear"
        if case["support"]:
            return "The client asks for support"
        if case["personal_data"] != "no":
            return "Personal data, or not clear"
        if legal := LEGAL.search(text):
            return f'"{legal[0]}"'
        sender = f" {plain(case['sender_name'])} "
        names = [client["Main contact"], *(p["Full name"] for p in client["People"])]
        if not any(f" {plain(name).split()[0]} " in sender and f" {plain(name).split()[-1]} " in sender for name in names):
            return "Someone else wrote it"
        return ""

    def _earlier(self, case, others):
        arrived = case["arrived"].date()
        first = _a_year_before(arrived)
        old = [row for row in self.history.sheets["Earlier complaints"]
               if row["Client ID"] == case["client"] and first <= row["Date received"] <= arrived]
        new = [other["number"] for other in others if first <= other["arrived"].date()]
        return ", ".join([in_words(row["Date received"]) for row in old] + new)

    def _ask(self, model, text, main, about):
        """The AI model has to agree. Gives (number of the condition, problem, the model's own words)."""
        subject = "a charge that was wrong" if main.sheet == "Charges" else "money or a pension that came late"
        for place, question, problem in (
                (1, "second_problem", "The client may complain about something else too"), (5, "legal", "The client may mention legal action"),
                (5, "for_another", "Someone else may have written it"), (5, "vulnerable", "The client may need extra support")):
            try:
                yes, full = getattr(model, question)(text, subject)
            except reader.NoUsableAnswer as error:
                yes, full = True, str(error)
            yield place, problem if yes else "", f"{question}: {full}"
        try:
            answer, full = model.verdict(text, [(s.id, self.suggestions._for_model(s)) for s in about],
                                         [(i, line) for i, (_, line) in self.suggestions.rules.items()])
            agrees = answer["answer"] == "no mistake"
        except reader.NoUsableAnswer as error:
            agrees, full = False, str(error)
        yield 3, "" if agrees else "The AI model does not agree that there was no mistake", full

    def check_payment(self, model, case, text, others):
        """May the agent pay back a charge by itself? Gives the 10 conditions as in `check`, and the model's own words.
        The amounts come from the fixed rules only. The model is asked only when the fixed rules see nothing against it."""
        client, found = self.clients.by_id[case["client"]], case["suggestion"] or {}
        timeline = self.history.timeline(case["client"])
        about = [s for s in timeline if s.id in found.get("records", [])]
        main = about[0] if case["kind"] == CHARGE and len(about) == 1 and about[0].sheet == "Charges" else None
        back = [m for m in main.money if m.lost] if main else []
        total = Decimal(found.get("lost") or 0) + Decimal(found.get("interest") or 0)
        band, _ = self.suggestions.highest_band(about, [{"text": m} for s in about for m in s.mistakes], case["kind"], case["client"])
        why = [self._one_client(case),
               "" if main and main.mistakes and len(back) == 1 else "The agent did not find exactly one charge with a mistake of ours",
               "Two documents give different rules" if any(line.startswith("Two documents") for line in found.get("attention", [])) else "",
               "" if found.get("outcome") == ACCEPT and main and main.mistakes else "The fixed rules and the agent do not both accept it",
               "; ".join(found.get("others", [])), self._signs(case, client, text), self._earlier(case, others),
               "On hold" if any(s.on_hold for s in timeline) else "",
               "" if back and 0 < total <= MOST_TO_PAY and total == back[0].amount + back[0].interest else f"The total is {pounds(total)}",
               "The facts allow a payment for upset" if band != SMALL or found.get("band") not in ("", SMALL) or "higher band" in found.get("band_reason", "")
               else f'The client may ask for more: "{more[0]}"' if (more := ASKS_FOR_MORE.search(text) or HAD_A_COST.search(text)) else ""]
        said = []
        if not any(why):
            for place, question, problem in (
                    (1, "second_problem", "The client may complain about something else too"), (5, "legal", "The client may mention legal action"),
                    (5, "for_another", "Someone else may have written it"), (5, "vulnerable", "The client may need extra support")):
                try:
                    yes, full = getattr(model, question)(text, "a charge that was wrong")
                except reader.NoUsableAnswer as error:
                    yes, full = True, str(error)
                said.append(f"{question}: {full}")
                why[place] = why[place] or (problem if yes else "")
            try:
                answer, full = model.verdict(text, [(s.id, self.suggestions._for_model(s)) for s in about],
                                             [(i, line) for i, (_, line) in self.suggestions.rules.items()])
                agrees = answer["answer"] == "mistake"
            except reader.NoUsableAnswer as error:
                agrees, full = False, str(error)
            said.append(full)
            why[3] = why[3] or ("" if agrees else "The AI model does not agree that we made this mistake")
        return [[condition, not problem, problem] for condition, problem in zip(PAY_CONDITIONS, why)], said

    def pay_story(self, case):
        """The fixed sentences for the letter about a charge that the agent pays back. The app fills in the charge, the day and the reason."""
        main = next(s for s in self.history.timeline(case["client"]) if s.id in case["suggestion"]["records"])
        row = next(row for row in self.history.sheets["Charges"] if row["Charge ID"] == main.id)
        service = "a same-day payment" if row["Service"] == SAME_DAY else row["Service"][0].lower() + row["Service"][1:]
        reason = ("Our records do not show that you asked for this service" if row["Did the client ask for the service?"] != "Yes"
                  else "Our records show that this charge should not have been taken")
        return (f"You told us that a charge of {pounds(row['Amount (pounds)'])} was wrong. We took it on {in_words(main.day)} for {service}. "
                f"{reason}. So this was our mistake, and we are sorry. We will pay the charge back, with interest from the day that we took it.")

    def story(self, case):
        """The fixed sentences for the letter. The app fills in only the dates, the amounts and the rule."""
        about = [s for s in self.history.timeline(case["client"]) if s.id in case["suggestion"]["records"]]
        main = self._main(case, about)
        if main.sheet == "Charges":
            row = next(row for row in self.history.sheets["Charges"] if row["Charge ID"] == main.id)
            service = "a same-day payment" if row["Service"] == "Same-day payment" else row["Service"].lower()
            how = main.notes[0][0].lower() + main.notes[0][1:]
            same_day = " The money was paid on the same day." if len(about) > 1 else ""
            return (f"You told us that a charge of {pounds(row['Amount (pounds)'])} was wrong. We took it on {in_words(main.day)} for {service}. "
                    f"Our records show that you {how.replace('asked for by', 'asked for this by')}.{same_day} The charge is the one in our list of "
                    "fees and charges. So we made no mistake.")
        row, end = self._row(main), in_words(self._ended(main))
        if main.sheet == "Transfers":
            start = f"You told us that your transfer was late. We had all your papers on {in_words(main.day)}, and the transfer finished on {end}."
        else:
            start = (f"You told us that your withdrawal was late. You asked for {pounds(row['Amount asked for (pounds)'])} from your {row['Product']} on "
                     f"{in_words(main.day)}, and we paid it on {end}.")
        return (f"{start} That is {main.used} working day{'' if main.used == 1 else 's'}. Our service standard allows {main.allowed} working days, "
                "without weekends and bank holidays. So it was on time, and we made no mistake.")
