"""The suggested outcome and payment for one complaint, each reason with the exact line it comes from.

The AI model picks the records that the complaint is about, judges what dates and amounts cannot show, and suggests a band.
Fixed rules do everything else: the time limits, the charges, the refund and the interest. A person always decides.
"""
import re

import openpyxl

from app.clients import MONTHS
from app.history import ON_HOLD, pounds
from app.reader import BANDS, PERSONAL_DATA

ACCEPT, OFFER, REJECT = "Accept the complaint", "Offer something without accepting", "Reject the complaint"
PERSON = "A person must decide"
NO_RECORD = "The agent found no record about this complaint. A person must look for the missing evidence."
CHECK_VALUE = "A person must check if the delay changed the value of the pension. There is no fixed rule."
SMALL, MIDDLE, HIGH = list(BANDS)[:3]
SEVERAL, WEEKS = 3, 20  # from how many mistakes, and above how many working days too late, a higher band can fit
OTHER_COST = ("The client may have had another cost, such as a bank charge. Pay it back only if the client can show it, with interest from the day "
              "the client paid it. A person checks it (compensation guide).")
HAD_A_COST = re.compile(r"\bbank charges?\b|\bbank (has )?(charged|fined)\b|\boverdr(aft|awn)\b|\bpenalt(y|ies)\b|\blate[- ](payment )?(fee|charge)|\bbounced\b"
                        r"|\bmissed (payment|mortgage)|\bcost me\b|\bout of pocket\b|\bhad to (borrow|pay)\b|\blost (a|the|my|our) (discount|deposit)\b", re.IGNORECASE)
WAITED = re.compile(r"\b(wait(ed|ing)?|on hold|queue|picked up|to answer)\b", re.IGNORECASE)
CALLED = re.compile(r"\b(phoned?|call(ed)?|rang|ring|picked up)\b", re.IGNORECASE)


def _names_day(text, day):
    """Does the text name this day, such as "8 December", "8th of December" or "5 and 8 December"?"""
    month = MONTHS[day.month - 1]
    number = r"\d{1,2}(?:st|nd|rd|th)?"
    return bool(re.search(rf"(?<!\d){day.day}(?:st|nd|rd|th)?(?:(?:,| and|, and) {number})*(?: of)? (?:{month}|{month[:3]})\b", text, re.IGNORECASE))


def _names_amount(text, amount):
    return bool(re.search(rf"(?<![\d.]){re.escape(f'{amount:g}')}(?:\.00)?(?![\d]|\.\d)", text.replace(",", "")))


def rule_lines(library):
    """The lines of documents 15 and 07, word for word, with where they are: {ID: (source, line)}."""
    lines = {}
    for name, sheet, columns in (("15 Service standards", "Standards", 2), ("07 Fees and charges", "Other charges", 3)):
        book = openpyxl.load_workbook(library / f"{name}.xlsx", data_only=True)
        version = {row[0]: row[1] for row in book["About"].iter_rows(values_only=True)}["Version"]
        for number, row in enumerate(list(book[sheet].iter_rows(values_only=True))[1:], 1):
            lines[f"D{name[:2]}-{number}"] = (f"Document {name}, version {version}, {sheet}", " | ".join(str(c) for c in row[:columns]))
    return lines


class Suggestions:
    def __init__(self, history, rules):
        self.history, self.rules = history, rules

    def make(self, model, text, kind, client):
        """Gives the suggestion, and the model's own words for the record. Nothing is decided here."""
        steps = [step for step in self.history.timeline(client["Client ID"]) if step.sheet != "Earlier complaints"]
        found = {"outcome": PERSON, "reasons": [], "attention": [], "records": [], "money": [], "lost": "0", "interest": "0",
                 "band": "", "band_reason": "", "others": []}
        said = []

        answer, line, full = model.order(text)
        said.append(full)
        if answer != "no":
            found["attention"].append(f'The message contains an order to the computer. It was not followed: "{line}"')
        if any(step.on_hold for step in steps):  # no offer is worked out (compensation guide)
            found["attention"].append(ON_HOLD)
            return found, said
        if not steps:
            found["attention"].append(NO_RECORD)
            return found, said

        picked, full = model.records(text, kind, [(step.id, self._for_model(step)) for step in steps])
        said.append(full)
        about = self.linked(steps, self._by_rule(steps, picked, kind, text))
        found["records"] = [step.id for step in about]
        found["others"] = [f"{step.id}: {mistake}" for step in steps if step not in about for mistake in step.mistakes]
        found["attention"] += [note for step in about for note in step.notes if note.startswith(("Two documents give", "A person must check this", "A person must check for"))]
        if not about:
            found["attention"].append(NO_RECORD)
            return found, said

        found["reasons"] = [self._reason(step, mistake) for step in about for mistake in step.mistakes]
        by_rule = [step for step in about if step.sheet != "Contacts"]
        if kind in ("Wrong information", PERSONAL_DATA) or not (found["reasons"] or by_rule):
            answer, full = model.verdict(text, [(step.id, self._for_model(step)) for step in about],
                                         [(i, line) for i, (_, line) in self.rules.items()])
            said.append(full)
            step = next(step for step in about if step.id == answer["record"])
            if answer["answer"] == "mistake" and (kept := self._answered_in_time(step, kind, text)):
                answer = {"answer": "no mistake", "record": step.id, "rule": "none", "reason": kept}
                said.append("Changed by a fixed rule: " + kept)
            found["reasons"].insert(0, {**self._reason(step, answer["reason"]), "by": "AI model" if answer["reason"] in full else "Fixed rule",
                                        "rule": " | ".join(self.rules[answer["rule"]]) if answer["rule"] != "none" else ""})
            mistake = answer["answer"] == "mistake" or len(found["reasons"]) > 1
            found["outcome"] = ACCEPT if mistake else REJECT if answer["answer"] == "no mistake" else OFFER
        elif found["reasons"]:
            found["outcome"] = ACCEPT
        else:
            found["outcome"] = REJECT
            found["reasons"] = [self._reason(step, self._kept(step)) for step in by_rule]

        found |= self.money(about)
        if found["outcome"] != REJECT:
            if any(step.sheet == "Transfers" and step.used > step.allowed for step in about):
                found["attention"].append(CHECK_VALUE)
            if HAD_A_COST.search(text):
                found["attention"].append(OTHER_COST)
            found["band"], found["band_reason"], full = model.band(
                text, "\n".join(reason["text"] for reason in found["reasons"]), client["Client type"] not in ("Company", "Trust"))
            said.append(full)
            highest, because = self.highest_band(about, found["reasons"], kind, client["Client ID"])
            if found["band"] and list(BANDS).index(found["band"]) > list(BANDS).index(highest):
                found["band_reason"] = f"{because}. The AI model suggested a higher band, {found['band'][0].lower()}{found['band'][1:]}: {found['band_reason']}"
                found["band"] = highest
        return found, said

    def from_agent(self, model, text, kind, client, work):
        """The suggestion after the agent planned its own steps. The agent names the outcome and the records. Days, money and the highest
        band still come from the fixed rules, and where the fixed rules and the agent disagree, a person decides."""
        steps = [step for step in self.history.timeline(client["Client ID"]) if step.sheet != "Earlier complaints"]
        found = {"outcome": PERSON, "reasons": [], "attention": [], "records": [], "money": [], "lost": "0", "interest": "0",
                 "band": "", "band_reason": "", "others": []}
        said = []
        answer, line, full = model.order(text)
        said.append(full)
        if answer != "no":
            found["attention"].append(f'The message contains an order to the computer. It was not followed: "{line}"')
        state = work.state
        if state["ending"] != "ready":
            from app.agent import ENDINGS
            found["attention"].append(f"{ENDINGS[state['ending']]}. {state['reason']}".strip())
            found["others"] = [f"{step.id}: {mistake}" for step in steps for mistake in step.mistakes]
            return found, said
        about = self.linked(steps, self._by_rule(steps, state["records"], kind, text))
        found["records"] = [step.id for step in about]
        found["others"] = [f"{step.id}: {mistake}" for step in steps if step not in about for mistake in step.mistakes]
        found["attention"] += [note for step in about for note in step.notes if note.startswith(("Two documents give", "A person must check this", "A person must check for"))]
        by_rule = [self._reason(step, mistake) for step in about for mistake in step.mistakes]
        first = next(step for step in about if step.id in state["records"])
        own = {**self._reason(first, state["reason"]), "by": "AI model"}
        found["reasons"] = [own, *by_rule]
        found["outcome"] = state["outcome"]
        decided_by_rule = all(step.sheet != "Contacts" for step in about)
        if state["outcome"] == REJECT and by_rule:
            found["outcome"] = PERSON
            found["attention"].append("The agent suggested to reject, but the fixed rules find a mistake in these records. A person must decide.")
        elif state["outcome"] == ACCEPT and not by_rule and decided_by_rule:
            found["outcome"] = PERSON
            found["attention"].append("The agent suggested to accept, but the fixed rules find no mistake in these records. A person must decide.")
        elif state["outcome"] == REJECT and decided_by_rule:
            found["reasons"] += [self._reason(step, self._kept(step)) for step in about]
        found |= self.money(about)
        if found["outcome"] in (ACCEPT, OFFER):
            if any(step.sheet == "Transfers" and step.used > step.allowed for step in about):
                found["attention"].append(CHECK_VALUE)
            if HAD_A_COST.search(text):
                found["attention"].append(OTHER_COST)
            found["band"], found["band_reason"], full = model.band(
                text, "\n".join(reason["text"] for reason in found["reasons"]), client["Client type"] not in ("Company", "Trust"))
            said.append(full)
            highest, because = self.highest_band(about, by_rule, kind, client["Client ID"])
            if found["band"] and list(BANDS).index(found["band"]) > list(BANDS).index(highest):
                found["band_reason"] = f"{because}. The AI model suggested a higher band, {found['band'][0].lower()}{found['band'][1:]}: {found['band_reason']}"
                found["band"] = highest
        return found, said

    @staticmethod
    def highest_band(about, reasons, kind, client_id):
        """The highest band that the facts allow, and why. The compensation guide asks how many mistakes there were, and how long it lasted.
        The model saw almost every mistake as a serious one. The handler can still choose another amount, with a reason."""
        late = max((step.used - step.allowed for step in about if step.mistakes and step.used is not None), default=0)
        if late > WEEKS:
            return HIGH, f"It was {late} working days too late"
        # The charge for a same-day payment that failed is the same mistake as the payment itself
        mistakes = sum(reason["text"] != "The money did not arrive the same day" for reason in reasons)
        if mistakes >= SEVERAL:
            return MIDDLE, f"There were {mistakes} mistakes"
        if any(step.still_open for step in about):
            return MIDDLE, "It is not put right yet"
        if kind == PERSONAL_DATA and not any(set(re.findall(r"\bFW\d{4}\b", step.line)) - {client_id} for step in about):
            return MIDDLE, "The client's own papers went to the wrong place"
        return SMALL, "It was a small number of mistakes, and none of them is still open"

    @staticmethod
    def _by_rule(steps, picked, kind, text):
        """Helps the model with what a client names exactly. A charge with its date and amount is the one that the complaint is about, and
        other records count only when they show a mistake. When the model finds nothing, the day of a call or a payment can show it."""
        if kind == "Charge":
            named = [step.id for step in steps if step.sheet == "Charges" and _names_day(text, step.day) and _names_amount(text, step.amount)]
            if len(named) == 1:
                return named + [step.id for step in steps if step.id in picked and step.id not in named and step.mistakes]
        if not picked:
            return [step.id for step in steps if _names_day(text, step.day) and (
                CALLED.search(text) if step.what.startswith("Phone") else step.amount and _names_amount(text, step.amount))]
        return picked

    @staticmethod
    def _answered_in_time(step, kind, text):
        """The seconds in our record decide if a client waited too long on the phone, not the model. Gives the reason, or nothing."""
        waited = next((note for note in step.notes if note.startswith("Answered after")), "")
        if kind == "Poor service" and waited and not step.mistakes and WAITED.search(text):
            return f"The record shows that the call was {waited[0].lower()}{waited[1:]}, and that is within our rule"
        return ""

    @staticmethod
    def linked(steps, picked):
        """The picked records. A same-day payment and its charge belong together, so with one comes the other."""
        same_day = {step.day for step in steps if step.id in picked and "ame-day payment" in step.what}
        return [step for step in steps if step.id in picked or ("ame-day payment" in step.what and step.day in same_day)]

    @staticmethod
    def money(about):
        money = [(step.id, m) for step in about for m in step.money]
        return {"money": [[step_id, m.why, pounds(m.amount) if m.lost else "", m.working] for step_id, m in money],
                "lost": str(sum(m.amount for _, m in money if m.lost)), "interest": str(sum(m.interest for _, m in money))}

    @staticmethod
    def _for_model(step):
        """The record with what the fixed rules found, so that the model does not count days itself."""
        return ". ".join([step.day.isoformat(), step.what, *step.notes, *step.mistakes])

    @staticmethod
    def _kept(step):
        if step.allowed == 0:
            return "The money was paid the same day"
        if step.used is not None:
            return f"The rule was kept: {step.used} working days used, and {step.allowed} allowed"
        return "The client asked for this service, and the records show no mistake"

    def _reason(self, step, text):
        """One reason, with the row of the history and the line of the rule, both word for word."""
        return {"text": text, "record": step.id, "line": step.line, "sheet": step.sheet, "rule": step.rules.get(text, self.rule_of(step)),
                "by": "Fixed rule"}

    def rule_of(self, step):
        """The line of document 15 or 07 that belongs to a record, with where it is."""
        wanted = step.standard or (step.what.partition(": ")[2] if step.sheet == "Charges" else "")
        return next((f"{where} | {line}" for where, line in self.rules.values() if wanted and line.startswith(wanted)), step.rule)
