"""Each row of the compensation guide's tables, and each condition of a simple case, on records that are made up here.

The practice messages do not touch every row, so this file does. A pretend model takes the place of Gemma.
"""
import unittest
from datetime import date
from decimal import Decimal

from test_simple import SimpleTest

from app import main
from app.cases import BY_AGENT, NEW
from app.history import ON_HOLD, History, charge_list
from app.reader import BANDS
from app.suggest import ACCEPT, OTHER_COST, CHECK_VALUE, REJECT, Suggestions, rule_lines

TODAY, RULES = date(2027, 1, 4), rule_lines(main.LIBRARY)
DATA = main.PROJECT / "data"


class Records(unittest.TestCase):
    """One client, FW9001, whose records are only what a test adds."""

    def setUp(self):
        self.history = History(DATA / "client-history.xlsx", DATA / "base-rates.xlsx", TODAY, charge_list(RULES), {"FW9001": "Individual", "FW9002": "Company"})
        self.columns = {sheet: list(rows[0]) for sheet, rows in self.history.sheets.items()}
        self.history.sheets = {sheet: [] for sheet in self.history.sheets}

    def add(self, sheet, *values, client="FW9001", **more):
        """The values follow the columns after the client ID."""
        names = self.columns[sheet]
        row = dict.fromkeys(names) | {names[0]: f"{sheet[0]}{len(self.history.sheets[sheet]) + 901}", "Client ID": client}
        self.history.sheets[sheet].append(row | dict(zip(names[2:], values)) | more)

    def withdrawal(self, asked, paid, amount=10000, got=None, same_day=None, product="Investment Account", note=None, status=None):
        self.add("Withdrawals", product, amount, asked, "Yes" if same_day else "No", same_day, paid, (got or amount) if paid else None,
                 status or ("Paid" if paid else "In progress"), note)

    def charge(self, service, day, amount, asked="Yes", note="Asked for by phone", client="FW9001"):
        self.add("Charges", service, day, amount, asked, note, client=client)

    def steps(self, client="FW9001"):
        return self.history.timeline(client)

    def money(self, client="FW9001"):
        """[(amount to put back, or 0, first day, last day, interest)]"""
        return [(float(m.amount) if m.lost else 0, m.first, m.last, m.interest) for s in self.steps(client) for m in s.money]

    def lost(self, client="FW9001"):
        return sum(m[0] for m in self.money(client))


class Guide(Records):
    # Money lost, and the days that count for interest

    def test_a_charge_that_the_client_did_not_ask_for(self):
        self.charge("Same-day payment", date(2026, 12, 7), 25, asked="No")
        self.assertEqual(self.money(), [(25, date(2026, 12, 7), TODAY, Decimal("0.10"))])

    def test_a_charge_taken_twice(self):
        """Also when the record says that the client asked for the service. Only the second one is put back."""
        self.charge("Paper statements", date(2026, 3, 2), 10)
        self.charge("Paper statements", date(2026, 11, 9), 10)
        first, second = self.steps()
        self.assertEqual((first.mistakes, second.mistakes), ([], ["We took this charge twice: also on 2 March 2026"]))
        self.assertEqual(self.lost(), 10)

    def test_a_yearly_charge_a_year_later_is_right(self):
        self.charge("Paper statements", date(2026, 1, 2), 10)
        self.charge("Paper statements", date(2027, 1, 2), 10)
        self.assertEqual(self.lost(), 0)

    def test_two_same_day_payments_have_two_charges(self):
        for _ in range(2):
            self.withdrawal(date(2026, 12, 7), date(2026, 12, 7), same_day="10:00")
            self.charge("Same-day payment", date(2026, 12, 7), 25)
        self.assertEqual(self.lost(), 0)
        self.charge("Same-day payment", date(2026, 12, 7), 25)
        self.assertEqual(self.lost(), 25)

    def test_an_opening_charge_is_for_companies_and_only_once(self):
        self.charge("Opening an Investment Account", date(2026, 10, 5), 150, client="FW9002")
        self.assertEqual(self.lost("FW9002"), 0)
        self.charge("Opening an Investment Account", date(2026, 11, 5), 150, client="FW9002")
        self.assertEqual(self.lost("FW9002"), 150)
        self.charge("Opening an Investment Account", date(2026, 10, 5), 150)
        self.assertEqual(self.lost(), 150)
        self.assertIn("this is free", self.steps()[0].mistakes[0])

    def test_a_service_that_is_always_free(self):
        for service in ("Transfer out", "Normal withdrawal", "Starting a flexible income from a pension"):
            self.charge(service, date(2026, 12, 7), 40)
        self.assertEqual(self.lost(), 120)

    def test_a_charge_that_is_too_high(self):
        self.charge("Paper statements", date(2026, 12, 7), 15)
        self.assertEqual(self.lost(), 5)
        self.assertIn("We took 15 pounds, but our list of fees says 10 pounds", self.steps()[0].mistakes)

    def test_a_charge_that_the_list_does_not_have_goes_to_a_person(self):
        self.charge("Letter by courier", date(2026, 12, 7), 40)
        self.assertEqual((self.lost(), self.steps()[0].mistakes), (0, []))
        self.assertIn("A person must check this charge", self.steps()[0].notes[-1])

    def test_paper_statements_for_a_client_who_needs_them(self):
        self.add("Contacts", date(2026, 5, 6), "Phone", "From client", "I am partially sighted and need letters on paper.")
        self.charge("Paper statements", date(2026, 12, 7), 10)
        self.assertEqual(self.lost(), 10)

    def test_a_same_day_payment_that_came_later(self):
        """The guide puts the 25 pounds back whenever the money did not arrive the same day, also when it was approved too late."""
        for approved in ("11:20", "9:05", "13:00", "15:40", None):
            with self.subTest(approved):
                self.setUp()
                self.withdrawal(date(2026, 12, 7), date(2026, 12, 9), same_day=approved or "?")
                self.charge("Same-day payment", date(2026, 12, 7), 25)
                self.assertEqual(self.money(), [(25, date(2026, 12, 7), TODAY, Decimal("0.10"))])
                payment = next(s for s in self.steps() if s.sheet == "Withdrawals")
                self.assertEqual(bool(payment.mistakes), approved in ("11:20", "9:05"))

    def test_a_same_day_payment_asked_for_today_can_still_arrive(self):
        self.withdrawal(TODAY, None, same_day="10:00")
        self.charge("Same-day payment", TODAY, 25)
        self.assertEqual(self.lost(), 0)

    def test_a_same_day_payment_later_than_a_normal_one(self):
        """5 working days after Monday 7 December is the 14th. It came on the 16th, so 2 days count."""
        self.withdrawal(date(2026, 12, 7), date(2026, 12, 16), same_day="10:00")
        self.assertEqual(self.money(), [(0, date(2026, 12, 15), date(2026, 12, 16), Decimal("2.74"))])

    def test_a_late_withdrawal(self):
        self.withdrawal(date(2026, 11, 3), date(2026, 11, 20))  # the example of the guide: due on 10 November
        self.assertEqual(self.money(), [(0, date(2026, 11, 11), date(2026, 11, 20), Decimal("13.70"))])

    def test_a_late_withdrawal_that_is_not_paid_yet(self):
        self.withdrawal(date(2026, 12, 14), None)
        self.assertEqual(self.money(), [(0, date(2026, 12, 22), TODAY, Decimal("19.18"))])

    def test_too_little_paid(self):
        self.withdrawal(date(2026, 11, 3), date(2026, 11, 10), got=9500)
        self.assertEqual(self.money()[0][:3], (500, date(2026, 11, 11), TODAY))

    def test_too_little_and_too_late(self):
        """The missing 500 pounds have interest once, and the 9,500 pounds only for the late days."""
        self.withdrawal(date(2026, 11, 3), date(2026, 11, 20), got=9500)
        self.assertEqual(self.money(), [(0, date(2026, 11, 11), date(2026, 11, 20), Decimal("13.01")), (500, date(2026, 11, 11), TODAY, Decimal("3.77"))])

    def test_too_little_with_a_same_day_payment(self):
        self.withdrawal(date(2026, 12, 7), date(2026, 12, 7), got=9000, same_day="10:00")
        self.assertEqual(self.money(), [(1000, date(2026, 12, 8), TODAY, Decimal("3.84"))])

    # When to stop

    def test_a_transfer_on_hold(self):
        self.add("Transfers", "Out", 9000, date(2026, 11, 2), None, "On hold", None)
        step, = self.steps()
        self.assertTrue(step.on_hold)
        self.assertEqual((step.notes, step.mistakes, step.money), ([ON_HOLD], [], []))

    # The time limits of document 15 that no practice message touches

    def test_an_email_needs_an_answer_in_1_working_day(self):
        self.add("Contacts", date(2026, 12, 7), "Email", "From client", "Asked for a form.")
        self.add("Contacts", date(2026, 12, 11), "Email", "To client", "Sent the form.")
        self.assertEqual(self.steps()[0].mistakes, ["Answered late: 4 working days, and 1 allowed"])
        self.add("Contacts", date(2026, 12, 14), "Email", "From client", "Asked for a form. We replied the same day.")
        self.assertEqual(self.steps()[2].mistakes, [])

    def test_a_long_wait_on_the_phone(self):
        for seconds, mistakes in ((60, 0), (61, 1)):
            self.setUp()
            self.add("Contacts", date(2026, 12, 7), "Phone", "From client", "Asked a question.", None, None, seconds)
            self.assertEqual(len(self.steps()[0].mistakes), mistakes)


class PretendAnswers:
    """The model picks every record, finds no mistake by itself, and always suggests the highest band."""
    def order(self, text): return "no", "", "{}"
    def records(self, text, kind, lines): return [i for i, _ in lines], "{}"
    def verdict(self, text, records, rules): return {"answer": "not shown", "record": records[0][0], "rule": "none", "reason": "Not shown."}, "{}"
    def band(self, text, reasons, is_person): return list(BANDS)[-1], "It was serious", "{}"


class Suggested(Records):
    def suggest(self, text="Something went wrong.", kind="Late payment or transfer"):
        return Suggestions(self.history, RULES).make(PretendAnswers(), text, kind, {"Client ID": "FW9001", "Client type": "Individual"})[0]

    def test_a_late_transfer_asks_a_person_to_check_the_value(self):
        self.add("Transfers", "In", 9000, date(2026, 11, 2), date(2026, 12, 14), "Done", None)
        self.assertIn(CHECK_VALUE, self.suggest()["attention"])

    def test_a_transfer_on_time_without_an_update_does_not(self):
        self.add("Transfers", "Out", 9000, date(2026, 11, 2), date(2026, 11, 20), "Done", None)
        found = self.suggest()
        self.assertEqual(found["outcome"], ACCEPT)
        self.assertNotIn(CHECK_VALUE, found["attention"])

    def test_another_cost(self):
        self.withdrawal(date(2026, 11, 3), date(2026, 11, 20))
        self.assertIn(OTHER_COST, self.suggest("My mortgage bounced and the bank charged me 35 pounds.")["attention"])
        self.assertNotIn(OTHER_COST, self.suggest("You charged me and it took too long.")["attention"])

    def test_a_right_charge_is_rejected_and_a_double_one_is_accepted(self):
        self.charge("Paper statements", date(2026, 3, 2), 10)
        self.assertEqual(self.suggest(kind="Charge")["outcome"], REJECT)
        self.charge("Paper statements", date(2026, 3, 9), 10)
        self.assertEqual((self.suggest(kind="Charge")["outcome"], self.suggest(kind="Charge")["lost"]), (ACCEPT, "10"))

    def test_the_highest_band_follows_how_late_it_was(self):
        """The limits for the highest band. The model always suggests the highest band here."""
        for paid, band in ((date(2026, 2, 12), 0), (date(2026, 3, 9), 0), (date(2026, 3, 10), 2), (date(2026, 10, 1), 2)):
            with self.subTest(paid):
                self.setUp()
                self.withdrawal(date(2026, 2, 2), paid)
                self.assertEqual(self.suggest()["band"], list(BANDS)[band])


class Conditions(SimpleTest):
    """The parts of the 8 conditions that K6 does not break."""

    def stops(self, number, case):
        self.assertEqual(case["status"], NEW)
        self.assertIn(number, self.failed(case))
        self.assertEqual(self.final(), [])

    def test_2_a_charge_that_is_not_the_one_in_document_07(self):
        for change in ({"Amount (pounds)": 35}, {"Service": "Letter by courier"}):
            with self.subTest(change):
                self.setUp()
                row = next(r for r in self.cases.suggestions.history.sheets["Charges"] if r["Charge ID"] == "C006")
                row.update(change)
                self.stops(3, self.complain("FW2001"))

    def test_2_the_opening_charge_of_a_company_can_be_a_simple_case(self):
        sheets = self.cases.suggestions.history.sheets
        sheets["Charges"] = [r for r in sheets["Charges"] if r["Charge ID"] != "C002"]
        sheets["Charges"][0]["Note"] = "Asked for by email on 1 October 2026"
        self.model.says["kind"] = ("Charge", "Hello", "{}")
        self.model.says["records"] = (["C001"], "{}")
        client = self.cases.clients.by_id["FW2005"]
        case = self.email("The charge is wrong.\nFW2005", client["Main contact"], client["Email address"], on=date(2026, 12, 14), key="company")
        self.assertEqual((case["status"], self.failed(case)), (BY_AGENT, []))

    def test_3_a_same_day_charge_without_its_payment_on_record(self):
        sheets = self.cases.suggestions.history.sheets
        sheets["Withdrawals"] = [r for r in sheets["Withdrawals"] if r["Withdrawal ID"] != "W021"]
        self.stops(3, self.complain("FW2001"))

    def test_6_words_about_legal_action(self):
        for word in ("a tribunal", "small claims", "my attorney", "the Financial Ombudsman"):
            with self.subTest(word):
                self.setUp()
                self.stops(6, self.complain(text=f"My money took too long. Next I write to {word}."))

    def test_8_a_transfer_on_hold(self):
        self.history("Transfers", **{"Transfer ID": "T901", "Client ID": "FW1002", "In or out": "Out", "Amount (pounds)": 900,
                                     "Full papers received": date(2026, 12, 10), "Status": "On hold"})
        self.stops(8, self.complain())


if __name__ == "__main__":
    unittest.main()
