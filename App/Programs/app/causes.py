"""Why clients complain, for the report that the Complaints Manager makes every 3 months (document 13). Fixed rules only.

The cause is the first mistake in the records that the complaint is about. Each complaint counts once.
"""
from datetime import date

from app.reader import PERSONAL_DATA
from app.suggest import ACCEPT

NOT_YET, NO_MISTAKE, NOT_CLEAR = "Not looked into yet", "No mistake found in the records", "The records do not show it"
NOT_SAFE, WRONG = "Personal data was not kept safe", "Our staff gave wrong information"
# (sheet of the history, words in the mistake, the cause)
CAUSES = (("Withdrawals", "aid late", "A withdrawal was late"), ("Withdrawals", "Not paid", "A withdrawal was late"),
          ("Withdrawals", "same-day payment", "A same-day payment did not arrive the same day"), ("Withdrawals", "too little", "We paid too little"),
          ("Transfers", "inished", "A transfer took too long"), ("Transfers", "No update", "No update during a transfer"),
          ("Charges", "", "We took a charge by mistake"), ("Address changes", "", "An address was changed late"),
          ("Contacts", "We aim to answer", "A long wait on the phone"), ("Contacts", "call back", "A call back was late or not made"),
          ("Contacts", "nswered", "A message was answered late"))


def cause(case, timeline):
    found = case["suggestion"]
    if case["kind"] == PERSONAL_DATA:
        return NOT_SAFE
    if not found or found.get("failed"):
        return NOT_YET
    if not found["records"]:  # nothing on record, or a payment on hold
        return NOT_CLEAR
    for step in timeline:
        for mistake in step.mistakes if step.id in found["records"] else ():
            return next(name for sheet, words, name in CAUSES if step.sheet == sheet and words in mistake)
    if case["kind"] == "Wrong information" and (case["decision"] or found)["outcome"] == ACCEPT:
        return WRONG
    return NO_MISTAKE


def month_after(day, months):
    """The first day of the month, a number of months later or earlier."""
    count = day.year * 12 + day.month - 1 + months
    return date(count // 12, count % 12 + 1, 1)


def top(counts, most=3):
    """The most common mistakes of ours. {cause: number}. With the same number, all of them are named."""
    ours = sorted(((name, n) for name, n in counts.items() if name not in (NOT_YET, NO_MISTAKE, NOT_CLEAR) and n), key=lambda c: (-c[1], c[0]))
    return [c for c in ours if len(ours) <= most or c[1] >= ours[most - 1][1]]
