"""Who approves. Fixed rules only."""
import unittest
from decimal import Decimal

import openpyxl

from helpers import PROJECT

from app.approval import ANOTHER_NEEDED, AWAY, approvers

NAMES = {"Complaints Manager": ["complaints"], "Customer Services team leader": ["teamleader"], "Head of Customer Services": ["headservice"],
         "Head of Customer Services and Head of Compliance": ["headservice", "headcompliance"]}


class Approvers(unittest.TestCase):
    def test_the_edges_of_each_amount(self):
        """P3-DEC-03"""
        for total, right in (("0", ["complaints"]), ("0.01", ["teamleader"]), ("250", ["teamleader"]), ("250.01", ["headservice"]),
                             ("2500", ["headservice"]), ("2500.01", ["headservice", "headcompliance"])):
            self.assertEqual(approvers(Decimal(total)), (right, ""))

    def test_every_practice_total(self):
        heading, *rows = openpyxl.load_workbook(PROJECT / "tests" / "practice-answers.xlsx", data_only=True)["Answers"].iter_rows(values_only=True)
        checked = [(row["Total (pounds)"], NAMES[row["Who decides"]]) for row in (dict(zip(heading, r)) for r in rows) if row["Who decides"] in NAMES
                   and row["Total (pounds)"] is not None]
        self.assertGreater(len(checked), 15)
        for total, right in checked:
            self.assertEqual(approvers(total)[0], right)

    def test_cover_when_somebody_is_away(self):
        """P3-DEC-07, K16"""
        self.assertEqual(approvers(100, away={"teamleader"}), (["headservice"], ""))
        self.assertEqual(approvers(0, away={"complaints"}), (["headservice"], ""))
        for total, away in ((100, {"teamleader", "headservice"}), (600, {"headservice"}), (3000, {"headcompliance"})):
            self.assertEqual(approvers(total, away=away), ([], AWAY))

    def test_nobody_approves_their_own_work(self):
        """P3-DEC-04, K3"""
        self.assertEqual(approvers(100, handler="teamleader"), ([], ANOTHER_NEEDED))
        self.assertEqual(approvers(3000, involved={"headcompliance"}), ([], ANOTHER_NEEDED))
        self.assertEqual(approvers(100, involved={"headservice"}, away={"teamleader"}), ([], ANOTHER_NEEDED))
        self.assertEqual(approvers(100, involved={"handler1"}), (["teamleader"], ""))


if __name__ == "__main__":
    unittest.main()
