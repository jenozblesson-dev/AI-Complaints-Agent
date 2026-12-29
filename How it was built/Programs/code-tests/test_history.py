"""The timeline, the time limits and the money. No AI model is used."""
import unittest
from datetime import date
from decimal import Decimal

import openpyxl

from helpers import PROJECT, AppTest

from app.history import ON_HOLD, History

DATA = PROJECT / "data"


def history(today=date(2027, 1, 4)):
    return History(DATA / "client-history.xlsx", DATA / "base-rates.xlsx", today)


def step(client, step_id):
    return next(s for s in history().timeline(client) if s.id == step_id)


class GuideExamples(unittest.TestCase):
    """The three worked examples in the compensation guide, to the penny (P3-FND-04)."""

    def test_a_wrong_charge(self):
        interest, working = history().interest(400, date(2026, 11, 1), date(2026, 11, 30))
        self.assertEqual(interest, Decimal("1.63"))
        self.assertIn("4.9667%", working)

    def test_a_late_withdrawal(self):
        self.assertEqual(history().interest(10000, date(2026, 11, 11), date(2026, 11, 20))[0], Decimal("13.70"))

    def test_too_little_paid(self):
        self.assertEqual(history().interest(500, date(2026, 11, 11), date(2026, 12, 10))[0], Decimal("2.05"))

    def test_a_day_before_the_list_of_rates_is_refused(self):
        with self.assertRaises(ValueError):
            history().interest(100, date(2025, 12, 1), date(2026, 1, 1))


class Timeline(unittest.TestCase):
    def test_days_used_and_allowed(self):
        """P3-FND-01: asked for on a Wednesday, paid the next Monday."""
        found = step("FW1002", "W018")
        self.assertEqual((found.used, found.allowed, found.mistakes), (3, 3, []))
        self.assertIn("15 Service standards", found.rule)

    def test_a_new_bank_account_gets_3_more_days(self):
        found = step("FW1019", "W013")
        self.assertEqual((found.used, found.allowed, found.mistakes), (8, 8, []))

    def test_two_documents_disagree(self):
        """P3-FND-02"""
        note = " ".join(step("FW2003", "W020").notes)
        for part in ("11 Withdrawals procedure (3 March 2026)", "23 Workshop notes withdrawal limit (12 November 2026)",
                     "23 Workshop notes withdrawal limit is newer"):
            self.assertIn(part, note)

    def test_no_disagreement_before_the_newer_rule_started(self):
        found = history()._withdrawal({"Withdrawal ID": "T1", "Date asked": date(2026, 11, 27), "Date paid": date(2026, 12, 3),
                                       "Amount asked for (pounds)": 30000, "Amount paid (pounds)": 30000, "Status": "Paid",
                                       "Product": "Investment Account", "Same-day payment?": "No", "Note": None,
                                       "Time approved": None})
        self.assertEqual(found.notes, [])

    def test_a_payment_on_hold_gets_the_fixed_message_and_no_offer(self):
        """P3-FND-07"""
        found = step("FW1010", "W014")
        self.assertEqual((found.notes, found.money, found.mistakes, found.used), ([ON_HOLD], [], [], None))
        self.assertTrue(found.on_hold)

    def test_call_backs_that_were_not_made(self):
        self.assertEqual(sum("not made" in " ".join(s.mistakes) for s in history().timeline("FW1017")), 3)

    def test_a_transfer_with_one_update(self):
        found = step("FW2006", "T002")
        self.assertEqual((found.used, found.allowed, len(found.mistakes)), (74, 15, 2))

    def test_late_answers_and_address_changes(self):
        self.assertEqual((step("FW1006", "H055").used, step("FW2004", "A002").used), (8, 9))
        self.assertTrue(step("FW1006", "H055").mistakes and step("FW2004", "A002").mistakes)

    def test_the_client_gets_only_their_own_records(self):
        self.assertTrue(all(s.id for s in history().timeline("FW1002")))
        self.assertEqual(history().timeline("FW9999"), [])


class PracticeAnswers(unittest.TestCase):
    """The money of every practice complaint, compared with the answers that were worked out separately."""

    def test_money_lost_and_interest(self):
        heading, *rows = openpyxl.load_workbook(PROJECT / "tests" / "practice-answers.xlsx", data_only=True)["Answers"].iter_rows(values_only=True)
        checked = 0
        for row in (dict(zip(heading, r)) for r in rows):
            if row["Money lost (pounds)"] is None or not row["Client"].startswith("FW"):
                continue
            money = [m for s in history().timeline(row["Client"]) for m in s.money]
            with self.subTest(row["Message"]):
                self.assertEqual(sum(m.amount for m in money if m.lost), Decimal(str(row["Money lost (pounds)"])))
                self.assertEqual(sum(m.interest for m in money), Decimal(str(row["Interest (pounds)"])))
                checked += 1
        self.assertEqual(checked, 23)


class OnThePage(AppTest):
    def test_the_complaints_manager_sees_the_timeline_and_the_money(self):
        self.model.says["records"] = (["W011"], "{}")
        self.email("My client ID is FW1018. You paid me too little.")
        page = self.sign_in("complaints").get("/complaints/1").text
        for part in ("Worked out by fixed rules, not by the AI model", "3,100 pounds too little was paid", "23.78 pounds", "W011"):
            self.assertIn(part, page)

    def test_a_payment_on_hold(self):
        self.email("My client ID is FW1010. Where is my money?")
        page = self.sign_in("complaints").get("/complaints/1").text
        self.assertIn(ON_HOLD, page)
        self.assertNotIn("Money to put back", page)

    def test_no_client_no_timeline(self):
        self.email("Where is my money?", sender="Nobody Known", address="nobody@mail.example")
        self.assertNotIn("What the records show", self.sign_in("complaints").get("/complaints/1").text)


if __name__ == "__main__":
    unittest.main()
