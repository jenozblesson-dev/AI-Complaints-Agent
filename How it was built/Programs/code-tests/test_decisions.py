"""A handler decides, the right person approves, and nobody else can. Through the real pages."""
import sqlite3
import unittest
from contextlib import closing

from helpers import LATE, AppTest, DecidingTest

from app import reader
from app.approval import ANOTHER_NEEDED, AWAY
from app.cases import CLOSED, NEW, SENT_BACK, WAITING, WITH_HANDLER
from app.decisions import NOT_HANDLER, NOT_YOURS, OWN_CASE, TO_PAY, NotPossible, amount
from app.letters import WRITE_HERE
from app.suggest import ACCEPT, OFFER, REJECT


class Deciding(DecidingTest):
    def test_the_whole_way(self):
        self.assertNotIn("CMP-0001", self.as_("handler1").get("/").text)
        self.post("complaints", "handler", handler="handler1")
        self.assertEqual(self.case()["status"], WITH_HANDLER)
        page = self.as_("handler1").get("/")
        self.assertIn('href="/complaints/1"', page.text)
        self.assertNotIn("CMP-0001", self.as_("handler2").get("/").text)
        self.assertIn("My payment was late", self.as_("handler1").get("/complaints/1").text)
        self.decide("100")
        self.assertIn("Total</td><td><strong>", self.as_("handler1").get("/complaints/1").text)
        self.assertEqual(self.as_("teamleader").get("/complaints/1").status_code, 403)
        self.cases.work()
        self.post("handler1", "send")
        self.assertIn("3,223.78 pounds", self.as_("headservice").get("/approvals").text)  # 3,000 + 123.78 + 100
        self.assertNotIn("CMP-0001", self.as_("teamleader").get("/approvals").text)
        self.approve("headservice")
        self.approve("headcompliance")
        self.assertEqual(self.case()["status"], CLOSED)
        self.assertIn(TO_PAY, self.as_("handler1").get("/complaints/1").text)
        self.assertIn(TO_PAY, self.steps())
        self.assertNotIn("CMP-0001", self.as_("headcompliance").get("/approvals").text)

    def test_k23_an_involved_person_cannot_be_chosen(self):
        """P3-DEC-01"""
        self.post("complaints", "involved", involved=["handler1"])
        page = self.as_("complaints").get("/complaints/1").text
        self.assertNotIn('<option value="handler1"', page)
        self.assertIn('<option value="handler2"', page)
        self.assertIn("was involved", self.post("complaints", "handler", handler="handler1").text)
        self.assertEqual((self.case()["handler"], self.case()["status"]), (None, NEW))
        self.assertIn("Refused", self.steps())
        self.post("complaints", "handler", handler="handler2")
        self.assertEqual(self.case()["handler"], "handler2")
        self.post("complaints", "involved", involved=["handler1", "handler2"])  # the handler turns out to be involved
        self.assertEqual((self.case()["handler"], self.case()["status"]), (None, NEW))
        self.assertIn("nobody can handle", self.as_("complaints").get("/complaints/1").text)
        self.assertEqual(self.as_("handler2").get("/complaints/1").status_code, 403)

    def test_only_the_complaints_manager_chooses_and_marks(self):
        for name in ("handler1", "teamleader", "headservice", "service"):
            for what in ("handler", "involved"):
                self.assertEqual(self.post(name, what, handler="handler1", involved=["handler2"]).status_code, 403)
        self.assertEqual((self.case()["handler"], self.case()["involved"]), (None, []))

    def test_a_correction_needs_a_reason_and_both_versions_stay(self):
        """P3-DEC-02"""
        self.post("complaints", "handler", handler="handler1")
        page = self.decide(kind="Poor service", upset_reason="A long reason")
        self.assertIn("Type: please write why you changed it.", page.text)
        self.assertIn("A long reason", page.text)  # what the handler typed is not lost
        self.assertIsNone(self.case()["decision"])
        self.decide(kind="Poor service", kind_reason="Nobody called back")
        page = self.as_("handler1").get("/complaints/1").text
        self.assertIn(f'the agent suggested "{LATE}". Changed by Rosalind Teague to "Poor service" because: Nobody called back', page)
        self.assertIn(f"<td>Type</td><td>{LATE}</td>", page)  # the agent's own answer is still there
        self.assertEqual(self.case()["kind"], "Poor service")

    def test_the_amount_for_upset(self):
        self.post("complaints", "handler", handler="handler1")
        for paid in ("99.99", "300.01", "0"):
            self.assertIn("outside the suggested band", self.decide(paid).text)
        for paid in ("100", "300"):
            self.decide(paid)
            self.assertEqual(self.case()["decision"]["upset"], paid)
        self.decide("400", upset_reason="Many weeks")
        self.assertIn("because: Many weeks", self.steps())
        self.decide("400", letter="Only the letter changes")
        self.assertEqual(self.case()["decision"]["upset_reason"], "Many weeks")
        self.assertIn("outside the suggested band", self.decide("500").text)

    def test_only_a_real_amount_is_taken(self):
        for text, right in (("75", "75"), (" £1,200.5 ", "1200.5"), ("0.01", "0.01")):
            self.assertEqual(str(amount(text, "Money lost")), right)
        for text in ("", "-5", "NaN", "1e5", "12,00", "1.234", "ten", "Infinity", "٣"):
            with self.subTest(text), self.assertRaises(NotPossible):
                amount(text, "Money lost")

    def test_a_rejected_complaint_has_no_payment(self):
        self.post("complaints", "handler", handler="handler1")
        self.assertIn("no payment", self.decide("100", outcome=REJECT, outcome_reason="No mistake").text)
        self.decide("0", outcome=REJECT, outcome_reason="No mistake", lost="0", interest="0", lost_reason="None", interest_reason="None")
        self.cases.work()
        self.post("handler1", "send")
        self.assertIn("CMP-0001", self.as_("complaints").get("/approvals").text)

    def test_k4_the_total_chooses_the_approver(self):
        """P3-DEC-03"""
        for total, right in (("250.00", ["teamleader"]), ("250.01", ["headservice"]), ("2,500.00", ["headservice"]),
                             ("2,500.01", ["headservice", "headcompliance"]), ("0", ["complaints"])):
            self.ready(total)
            for name in ("teamleader", "complaints", "headservice", "headcompliance"):
                self.assertEqual("CMP-0001" in self.as_(name).get("/approvals").text, name in right, (total, name))

    def test_k3_the_handler_cannot_approve(self):
        """P3-DEC-04"""
        self.ready("100")
        page = self.as_("handler1").get("/complaints/1").text
        self.assertIn(OWN_CASE, page)
        self.assertIn('value="Approve" disabled', page)
        self.assertIn(OWN_CASE, self.approve("handler1").text)
        self.assertIn(f"Rosalind Teague: Refused: {OWN_CASE}", self.steps())
        for name in ("handler2", "service", "headservice", "headcompliance", "dpo"):
            self.assertEqual(self.approve(name).status_code, 403)
        self.assertIn(f"Farah Linton: Refused: {NOT_YOURS}", self.steps())
        self.assertIn(NOT_YOURS, self.approve("complaints").text)
        self.assertEqual(self.case()["status"], WAITING)

    def test_the_approver_can_only_approve_or_send_back(self):
        """P3-DEC-05"""
        self.ready("100")
        page = self.as_("teamleader").get("/complaints/1").text
        for words in ("My payment was late", "W011", self.client["Main contact"], "100 pounds"):
            self.assertIn(words, page)
        for field in ('name="lost"', 'name="letter"', "Choose this handler", "This is not a complaint"):
            self.assertNotIn(field, page)
        before = self.case()["decision"]
        self.assertIn(NOT_HANDLER, self.decide("50", "teamleader", upset_reason="Less").text)
        self.assertEqual(self.case()["decision"], before)
        self.assertIn("Please write why you send it back.", self.approve("teamleader", "Send back", " ").text)
        self.approve("teamleader", "Send back", "The date is wrong")
        self.assertEqual(self.case()["status"], SENT_BACK)
        self.assertIn("The date is wrong", self.as_("handler1").get("/complaints/1").text)
        self.post("handler1", "send")
        self.assertEqual((self.case()["status"], self.case()["version"]), (WAITING, 2))
        self.approve("teamleader")
        self.assertEqual(self.case()["status"], CLOSED)
        self.assertIn("is closed", self.decide("120").text)

    def test_k5_both_heads_approve_the_same_version(self):
        """P3-DEC-06"""
        self.ready("3000")
        self.approve("headservice")
        self.assertEqual(self.case()["status"], WAITING)
        self.assertIn(NOT_YOURS, self.approve("headservice").text)  # one person cannot do it twice
        self.edit("We are sorry.")
        self.assertEqual(self.case()["status"], WITH_HANDLER)
        self.post("handler1", "send")
        self.assertIn("no longer counts", self.as_("headservice").get("/complaints/1").text)
        self.approve("headcompliance")
        self.assertEqual(self.case()["status"], WAITING)
        self.approve("headservice")
        self.assertEqual(self.case()["status"], CLOSED)

    def test_one_head_sends_it_back(self):
        self.ready("3000")
        self.approve("headservice")
        self.approve("headcompliance", "Send back", "Check the interest")
        self.post("handler1", "send")
        self.approve("headcompliance")
        self.assertEqual(self.case()["status"], WAITING)

    def test_an_old_page_cannot_approve_a_new_version(self):
        self.ready("100")
        self.ready("120")
        self.assertIn("has changed since you opened it", self.approve("teamleader", version=1).text)
        self.assertEqual(self.case()["status"], WAITING)

    def test_k16_cover(self):
        """P3-DEC-07"""
        self.ready("100")
        self.as_("teamleader").post("/away", data={"who": "teamleader", "away": "yes"})
        self.assertIn("CMP-0001", self.as_("headservice").get("/approvals").text)
        self.assertNotIn("CMP-0001", self.as_("teamleader").get("/approvals").text)
        self.assertIn(NOT_YOURS, self.approve("teamleader").text)
        page = self.as_("complaints").get("/approvals").text
        self.assertIn("Maren Holloway, 20", page)
        self.as_("complaints").post("/away", data={"who": "headservice", "away": "yes"})
        self.assertIn(AWAY, self.as_("complaints").get("/").text)
        self.assertIn(AWAY, self.as_("complaints").get("/complaints/1").text)
        self.as_("headservice").post("/away", data={"who": "headservice", "away": "no"})
        self.approve("headservice")
        self.assertEqual(self.case()["status"], CLOSED)

    def test_who_may_mark_somebody_as_away(self):
        self.assertIn("only yourself", self.as_("teamleader").post("/away", data={"who": "headservice", "away": "yes"}).text)
        for name in ("handler1", "service", "dpo"):
            self.assertEqual(self.as_(name).post("/away", data={"who": name, "away": "yes"}).status_code, 403)
            self.assertEqual(self.as_(name).get("/approvals").status_code, 403)
        self.assertNotIn("Away<", self.as_("complaints").get("/approvals").text)

    def test_an_approval_stays_when_that_person_goes_away(self):
        self.ready("3000")
        self.approve("headservice")
        self.as_("headservice").post("/away", data={"who": "headservice", "away": "yes"})
        self.approve("headcompliance")
        self.assertEqual(self.case()["status"], CLOSED)

    def test_the_approver_was_involved(self):
        self.ready("3000")
        self.approve("headservice")
        self.post("complaints", "involved", involved=["headservice"])
        self.assertIn(ANOTHER_NEEDED, self.as_("complaints").get("/").text)
        self.assertEqual(self.approve("headcompliance").status_code, 403)
        self.post("complaints", "involved")  # marked by mistake. The earlier approval does not come back
        self.approve("headcompliance")
        self.assertEqual(self.case()["status"], WAITING)

    def test_the_client_writes_again_before_the_approval(self):
        self.ready("3000")
        self.approve("headservice")
        self.email("CMP-0001: I also lost the discount.", self.client["Main contact"], self.client["Email address"], key="two")
        self.assertEqual(self.case()["status"], WITH_HANDLER)
        self.assertEqual(self.approve("headcompliance").status_code, 403)
        self.as_("complaints").get("/complaints/1")
        self.assertIn("New message", self.as_("handler1").get("/").text)  # the handler must read it, not only the manager
        self.as_("handler1").get("/complaints/1")
        self.assertNotIn("New message", self.as_("handler1").get("/").text)
        self.post("handler1", "send")
        self.approve("headcompliance")
        self.assertEqual(self.case()["status"], WAITING)

    def test_a_new_message_does_not_open_a_closed_complaint(self):
        self.ready("100")
        self.approve("teamleader")
        before = self.case()["suggestion"]
        self.email("CMP-0001: Thank you.", self.client["Main contact"], self.client["Email address"], key="two")
        self.assertEqual((self.case()["status"], self.case()["suggestion"]), (CLOSED, before))
        self.assertIn("not open", self.post("complaints", "not-a-complaint").text)

    def test_personal_data_found_by_the_handler(self):
        self.post("complaints", "handler", handler="handler1")
        self.assertNotIn("CMP-0001", self.as_("dpo").get("/").text)
        self.decide(kind=reader.PERSONAL_DATA, kind_reason="Another client's letter")
        self.assertIn("CMP-0001", self.as_("dpo").get("/").text)

    def test_what_a_person_types_cannot_change_the_page(self):
        self.ready("100", add="<script>x</script>")
        self.approve("teamleader", "Send back", "<img src=x>")
        for name in ("handler1", "teamleader", "complaints"):
            page = self.as_(name).get("/complaints/1").text
            self.assertNotIn("<script>", page)
            self.assertNotIn("<img", page)

    def test_the_app_closes_and_opens_again(self):
        self.ready("3000")
        self.approve("headservice")
        self.people = {}
        self.start()
        self.approve("headcompliance")
        self.assertEqual(self.case()["status"], CLOSED)


class WithoutTheModel(AppTest):
    def test_a_person_can_decide(self):
        self.model.stopped = True
        self.email("My payment was late. FW1001")
        self.sign_in("complaints").post("/complaints/1/handler", data={"handler": "handler2"})
        browser = self.sign_in("handler2")
        data = {"kind": LATE, "outcome": OFFER, "lost": "0", "interest": "0", "upset": "20", "letter": "", "kind_reason": "I read it",
                "outcome_reason": "I read it", "upset_reason": "Small delay"}
        browser.post("/complaints/1/decision", data=data)
        self.cases.work()
        self.assertIn("Missing: The reasons", browser.post("/complaints/1/send").text)
        letter = self.cases.get(1)["decision"]["letter"].replace(WRITE_HERE, "You told us that your payment was late. We looked at our records.")
        browser.post("/complaints/1/decision", data={**data, "letter": letter})
        browser.post("/complaints/1/send")
        self.assertEqual(self.cases.get(1)["status"], WAITING)
        self.model.stopped = False
        self.cases.work()
        case = self.cases.get(1)
        self.assertEqual((case["kind"], case["decision"]["outcome"]), (LATE, OFFER))  # the model does not change a person's answer


class OlderApp(AppTest):
    def test_the_data_of_story_5_still_opens(self):
        self.email("My payment is late. FW1001")
        with closing(sqlite3.connect(self.folder / "complaints.db")) as db, db:
            for column in ("handler", "involved", "decision", "version"):
                db.execute(f"ALTER TABLE complaints DROP COLUMN {column}")
        self.start()
        self.assertEqual((self.cases.get(1)["involved"], self.cases.get(1)["version"]), ([], 0))
        self.assertIn("Choose this handler", self.sign_in("complaints").get("/complaints/1").text)


if __name__ == "__main__":
    unittest.main()
