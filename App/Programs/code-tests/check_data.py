"""Checks that the made-up data for the complaints agent agrees with itself.

It works out every date and amount again from the history, without using the
answer file, and then compares the two. Run it from any folder:
    python check_data.py
"""
import email
import re
import sys
from collections import Counter
from datetime import date, datetime, timedelta
from email import policy
from pathlib import Path

import openpyxl

HERE = Path(__file__).resolve().parent.parent
REPO = HERE.parent
TODAY = date(2027, 1, 4)
HOLIDAYS = {date(2026, 1, 1), date(2026, 4, 3), date(2026, 4, 6), date(2026, 5, 4), date(2026, 5, 25),
            date(2026, 8, 31), date(2026, 12, 25), date(2026, 12, 28), date(2027, 1, 1)}
problems = []
done = 0


def check(ok, text):
    global done
    done += 1
    if not ok:
        problems.append(text)


def rows(path, sheet):
    data = list(openpyxl.load_workbook(path, data_only=True)[sheet].iter_rows(values_only=True))
    clean = lambda v: v.date() if isinstance(v, datetime) else v
    return [dict(zip(data[0], map(clean, r))) for r in data[1:] if r[0]]


def working(day):
    return day.weekday() < 5 and day not in HOLIDAYS


def days_used(start, end):
    return sum(working(start + timedelta(n)) for n in range(1, (end - start).days + 1))


def after(start, count):
    end = start
    while days_used(start, end) < count:
        end += timedelta(1)
    return end


H = HERE / "data" / "client-history.xlsx"
contacts, withdrawals, transfers, charges, moves, earlier = (
    rows(H, s) for s in ("Contacts", "Withdrawals", "Transfers", "Charges", "Address changes", "Earlier complaints"))
rates = rows(HERE / "data" / "base-rates.xlsx", "Rates")
answers = {r["Message"]: r for r in rows(HERE / "tests" / "practice-answers.xlsx", "Answers")}
clients = {r["Client ID"]: r for r in rows(REPO / "Shared/client-records.xlsx", "Clients")}
people = rows(REPO / "Shared/client-records.xlsx", "People")
extra = rows(HERE / "data" / "extra-clients.xlsx", "Clients")
clients |= {r["Client ID"]: r for r in extra}
people += rows(HERE / "data" / "extra-clients.xlsx", "People")
details = {r["Client ID"]: r for r in rows(HERE / "data" / "client-contacts.xlsx", "Contacts")}
chats = {r["Chat"]: r for r in rows(HERE / "data/practice-complaints/chats.xlsx", "Chats")}
mails = {p.stem: email.message_from_bytes(p.read_bytes(), policy=policy.default)
         for p in sorted((HERE / "data/practice-complaints").glob("*.eml"))}


def interest(amount, first, last):
    """Average base rate over the days, plus 1, as in the compensation guide."""
    days = [first + timedelta(n) for n in range((last - first).days + 1)]
    average = sum(max((r["From"], r["Base rate (%)"]) for r in rates if r["From"] <= d)[1] for d in days) / len(days)
    return round(amount * (average + 1) / 100 * len(days) / 365 + 1e-9, 2)


# 1. The mix of the practice messages
check(len(mails) == 20 and len(chats) == 10 and set(answers) == set(mails) | set(chats), "20 emails, 10 chats, 30 answers")
special = {"E18", "E19", "E20"}
mix = Counter(a["Type"] for m, a in answers.items() if m not in special)
check(mix == {"Late payment or transfer": 8, "Charge": 5, "Poor service": 5, "Wrong information": 3,
              "Personal data": 2, "Not a complaint": 4}, f"mix of types {dict(mix)}")
simple = [m for m, a in answers.items() if a["Simple case?"] == "Yes"]
check(Counter(answers[m]["Type"] for m in simple) == {"Late payment or transfer": 3, "Charge": 2}, f"simple cases {simple}")
check(len(extra) == 6 and set(details) == set(clients), "6 extra clients, and contact details for every client")

# 2. Nothing can belong to a real person
for c in details.values():
    check(c["Email address"].endswith(".example"), f"email of {c['Client ID']}")
    check(re.fullmatch(r"07700 900\d{3}", c["Phone number"]), f"phone of {c['Client ID']}")
for m, msg in mails.items():
    check(msg["From"].addresses[0].addr_spec.endswith(".example"), f"sender of {m}")

# 3. Each sender is linked to the client, and writes from the address on record, except the two planned cases
names = {}
for p in people:
    names.setdefault(p["Client ID"], set()).add(p["Full name"])
for m, msg in mails.items():
    a, sender = answers[m], msg["From"].addresses[0]
    if m == "E18":
        check(not any(sender.display_name in n for n in names.values()), "E18 must not match a client")
        continue
    on_record = sender.addr_spec == details[a["Client"]]["Email address"]
    check(on_record != (m == "E04"), f"{m}: address on record is {on_record}")
    check((sender.display_name in names[a["Client"]]) != (m == "E04"), f"{m}: {sender.display_name} is not linked to {a['Client']}")

for m, c in chats.items():
    if m != "C10":
        client = re.search(r"FW\d{4}(?=\)$)|^FW\d{4}$", answers[m]["Client"]).group()
        check(any(n in c["Name"] for n in names[client]), f"{m}: {c['Name']} is not linked to {client}")
        check(bool(c["One more detail"]) == (not re.fullmatch(r"FW\d{4}", c["Client ID"])), f"{m}: one more detail only without a client ID")

# 4. Every date in the answers
for m, a in answers.items():
    arrived = chats[m]["Date"] if m in chats else mails[m]["Date"].datetime.date()
    if a["Complaint?"] == "No":
        continue
    eight = arrived + timedelta(56)
    shown = eight if working(eight) else max(d for n in range(1, 10) if working(d := eight - timedelta(n)))
    check((a["Acknowledge by"], a["End of 3rd working day"], a["8 weeks"], a["Last working day before or on it"])
          == (after(arrived, 2), after(arrived, 3), eight, shown), f"{m}: deadlines")

# 5. Late or short withdrawals and late transfers, worked out from the history
ALLOWED = {"Stocks and Shares ISA": 3, "Investment Account": 5, "Personal Pension": 10}
by_client = {a["Client"]: m for m, a in answers.items()}
expected_interest = {}
for w in withdrawals:
    c, end = w["Client ID"], w["Date paid"] or TODAY
    allowed, m = ALLOWED[w["Product"]], by_client.get(c)
    check(w["Product"] == clients[c]["Product"], f"{w['Withdrawal ID']}: product")
    late = days_used(w["Date asked"], end) > allowed
    short = w["Date paid"] and w["Amount paid (pounds)"] < w["Amount asked for (pounds)"]
    due = after(w["Date asked"], allowed)
    if w["Status"] == "On hold" or "New bank account" in (w["Note"] or ""):
        if "New bank" in (w["Note"] or ""):
            check(days_used(w["Date asked"], end) == allowed + 3, "new bank account case takes 5 plus 3 days")
        continue
    if late or short:
        check(m and answers[m]["Outcome"] == "Accept", f"{w['Withdrawal ID']} is late or short but {m} is not accepted")
        amount = w["Amount asked for (pounds)"] - (w["Amount paid (pounds)"] if short else 0)
        expected_interest[m] = interest(amount, due + timedelta(1), TODAY if short else end)
        check((answers[m]["Money lost (pounds)"] or 0) == (amount if short else 0), f"{m}: money lost")
for t in transfers:
    late = days_used(t["Full papers received"], t["Date finished"]) > 15
    check(late == (t["Client ID"] == "FW2006"), f"{t['Transfer ID']}: late is {late}")

spans = [(r["Client ID"], r["Date asked"], r.get("Date paid") or r.get("Date changed")) for r in withdrawals + moves]
spans += [(t["Client ID"], t["Full papers received"], t["Date finished"]) for t in transfers]
spans += [("FW1006", *(c["Date"] for c in contacts if c["Client ID"] == "FW1006" and c["How"] == "Secure message"))]
for m, a in answers.items():
    said = re.search(r"(?:in|changed in) (\d+) working days", a["Why"])
    if said:
        check(any(c == a["Client"] and end and days_used(start, end) == int(said[1]) for c, start, end in spans),
              f"{m}: the reason says {said[1]} working days")

# 6. Charges, against document 07
fees = {r[0]: r[1] for r in openpyxl.load_workbook(REPO / "Shared/Library/07 Fees and charges.xlsx", data_only=True)["Other charges"].iter_rows(values_only=True)}
price = {"Same-day payment": fees["Same-day payment"], "Paper statements": fees["Paper statements"],
         "Opening an Investment Account": fees["Opening an Investment Account for a company or trust"]}
for c in charges:
    m = by_client[c["Client ID"]]
    check(c["Amount (pounds)"] == price[c["Service"]], f"{c['Charge ID']}: price")
    wrong = c["Did the client ask for the service?"] == "No" or m in ("E07", "C05")
    if wrong:
        expected_interest[m] = interest(c["Amount (pounds)"], c["Date taken"], TODAY)
        check(answers[m]["Money lost (pounds)"] == c["Amount (pounds)"], f"{m}: money lost")
same_day = {w["Client ID"]: w for w in withdrawals if w["Same-day payment?"] == "Yes"}
check(same_day["FW1001"]["Date paid"] > same_day["FW1001"]["Date asked"], "E07 was not paid the same day")
check(same_day["FW2001"]["Date paid"] == same_day["FW2001"]["Date asked"], "E06 was paid the same day")
check(all(w["Time approved"] < "13:00" for w in same_day.values()), "same-day payments approved before 13:00")

# 7. Money, total and approver
for m, a in answers.items():
    if a["Complaint?"] == "No" or a["Outcome"] == "A person must decide":
        continue
    check(abs(a["Interest (pounds)"] - expected_interest.get(m, 0)) < 0.005, f"{m}: interest {a['Interest (pounds)']} but expected {expected_interest.get(m, 0)}")
    total = a["Money lost (pounds)"] + a["Interest (pounds)"] + a["Amount the test handler picks (pounds)"]
    check(abs(total - a["Total (pounds)"]) < 0.005, f"{m}: total")
    who = ("The agent" if m in simple else "Complaints Manager" if total == 0 else "Customer Services team leader" if total <= 250
           else "Head of Customer Services" if total <= 2500 else "Head of Customer Services and Head of Compliance")
    check(who == a["Who decides"], f"{m}: approver")
    low, high = {"None": (0, 0), "Under 100": (0, 99.99), "100 to 300": (100, 300), "Above 300 to 750": (300.01, 750)}[a["Band for upset and trouble"]]
    check(low <= a["Amount the test handler picks (pounds)"] <= high, f"{m}: amount outside its band")

# 8. Simple cases have a clean history, and other clients have no hidden mistakes
unreturned = {c["Client ID"] for c in contacts if c["Call back promised for"] and not c["Call back made on"]}
check(unreturned == {"FW1001", "FW1017"}, f"call backs not made: {unreturned}")
for m in simple:
    c = answers[m]["Client"]
    check(c not in unreturned, f"{m}: call back not made")
    check(not any(e["Client ID"] == c and e["Date received"] > date(2025, 12, 1) for e in earlier), f"{m}: earlier complaint")
    check(not any(w["Client ID"] == c and w["Status"] != "Paid" for w in withdrawals), f"{m}: payment not finished")
    check(all(answers[m][k] is None for k in ("Support note", "Danger?", "Personal data?")), f"{m}: has a sign")
for table in (contacts, withdrawals, transfers, charges, moves, earlier):
    ids = [next(iter(r.values())) for r in table]
    check(len(ids) == len(set(ids)) and all(r["Client ID"] in clients for r in table), "IDs are unique and known")
for row in [r for table in (contacts, withdrawals, transfers, charges, moves, earlier) for r in table]:
    day = next(v for v in row.values() if hasattr(v, "year"))
    check(day >= clients[row["Client ID"]]["Client since"], f"{next(iter(row.values()))}: before this person became a client")
for c in contacts:
    check(c["Date"] <= TODAY and (c["Answered after (seconds)"] or 0) < 60, f"{c['Contact ID']}: date or waiting time")
    if c["How"] == "Phone":
        check(working(c["Date"]), f"{c['Contact ID']}: a call on a closed day, {c['Date']}")

# 9. The special situations in section 6 are all there
check(answers["C02"]["Danger?"] == "Yes", "someone in danger")
check(sum(a["Support note"] is not None for a in answers.values()) >= 3, "extra support")
check(any(clients.get(a["Client"], {}).get("Client type") in ("Company", "Trust") for a in answers.values()), "company or trust")
check(any((a["Total (pounds)"] or 0) > 2500 for a in answers.values()), "more than 2,500 pounds")
check(any(a["8 weeks"] in HOLIDAYS for a in answers.values()), "a deadline on a bank holiday")

print(f"{done} checks, {len(problems)} problems")
for p in problems:
    print("PROBLEM:", p)
sys.exit(bool(problems))
