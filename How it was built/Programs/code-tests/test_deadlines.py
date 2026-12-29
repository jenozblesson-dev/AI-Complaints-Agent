"""Warnings before a deadline, the letter about a delay, the short closing letter, and opening a complaint again."""
import unittest
from datetime import date

from helpers import DecidingTest

from app.approval import ANOTHER_NEEDED
from app.cases import CLOSED, REOPENED, WAITING, WITH_HANDLER
from app.decisions import DELAYS, NOT_HANDLER, NOT_YOURS, amount, total
from app.letters import ABOUT_A_HOLD, NEVER, Letters
from app.suggest import OFFER, REJECT


class Deadlines(DecidingTest):
    """The complaint arrives on Monday 4 January 2027. Its 8 weeks end on Monday 1 March."""

    def on(self, *day):
        self.cases.today = self.cases.suggestions.history.today = date(*day)
        self.cases.work()

    def handled(self, name="handler1"):
        self.post("complaints", "handler", handler=name)

    def final(self):
        return [mail for mail in self.cases.box.sent_to(self.client["Email address"]) if "final" in mail["file"]]

    def closed(self, total="100"):
        self.ready(total)
        self.approve("teamleader")
        self.assertEqual(self.case()["status"], CLOSED)

    # 8 weeks

    def test_warnings_14_and_5_days_before(self):
        """P3-LOG-08"""
        for day, words in (((2027, 2, 14), None), ((2027, 2, 15), "in 14 days"), ((2027, 2, 24), "in 5 days"), ((2027, 2, 28), "in 1 day."),
                           ((2027, 3, 1), "due today"), ((2027, 3, 2), "was due on 1 March 2027")):
            self.on(*day)
            page = self.as_("complaints").get("/").text
            with self.subTest(day):
                if words:
                    self.assertIn(words, page)
                else:
                    self.assertNotIn("The final response", page)
        self.assertNotIn("final response is due", self.as_("service").get("/").text)
        self.assertEqual(self.steps().count("Warning to the Complaints Manager"), 3)  # 14 days, 5 days, and the day itself

    def test_a_closed_day_counts_from_the_working_day_before(self):
        self.email("My payment is late too. FW1002", on=date(2027, 1, 30), key="weekend")  # 8 weeks end on Saturday 27 March, after Good Friday
        case = self.cases.get(2)
        self.assertEqual((case["eight_weeks"], case["final_response_by"]), (date(2027, 3, 27), date(2027, 3, 25)))
        self.on(2027, 3, 20)
        self.assertIn("in 5 days", self.cases.warning(self.cases.get(2)))

    def test_no_warning_after_the_final_response(self):
        self.closed()
        self.on(2027, 2, 26)
        page = self.as_("complaints").get("/").text
        self.assertNotIn("final response is due", page)
        self.assertNotIn("Please update the client", page)

    # The letter that explains a delay

    def test_the_letter_waits_for_the_complaints_manager(self):
        """P3-LET-05"""
        self.handled()
        self.on(2027, 2, 28)
        self.assertNotIn("explains the delay", self.as_("complaints").get("/complaints/1").text)
        self.on(2027, 3, 1)
        manager = self.as_("complaints")
        self.assertIn("1 complaint waits for your approval", manager.get("/").text)
        self.assertIn("Letters that explain a delay", manager.get("/approvals").text)
        self.assertIn("Approve and send this letter", manager.get("/complaints/1").text)
        handler = self.as_("handler1").get("/complaints/1").text
        self.assertIn("It waits for Julian Okoro", handler)
        self.assertNotIn("Approve and send this letter", handler)
        self.assertNotIn("takes longer", str(self.cases.box.sent_to(self.client["Email address"])))
        self.assertIn(NOT_YOURS, self.post("handler1", "delay", reason=DELAYS[0]).text)
        self.assertIn("Please choose why", self.post("complaints", "delay", reason="Our computer is slow").text)
        self.assertEqual(self.post("complaints", "delay", reason=DELAYS[0]).status_code, 200)
        mail = self.cases.box.sent_to(self.client["Email address"])[0]
        for words in (DELAYS[0], "CMP-0001", "4 January 2027", "1 March 2027", "You can now ask the Financial Ombudsman Service", "www.financial-ombudsman.org.uk"):
            self.assertIn(words, mail["text"])
        self.assertEqual(len(mail["attachments"]), 1)
        self.assertNotIn("{", mail["text"])
        case = self.case()
        self.assertEqual((case["status"], case["next"], case["next_day"]), (WITH_HANDLER, "Update the client", date(2027, 3, 15)))
        self.assertNotIn("CMP-0001", manager.get("/approvals").text)
        self.assertIn(NOT_YOURS, self.post("complaints", "delay", reason=DELAYS[0]).text)  # pressed twice
        self.on(2027, 3, 3)
        self.assertNotIn("final response was due", manager.get("/").text)

    def test_nobody_gets_the_delay_letter_after_a_final_response(self):
        self.closed()
        self.on(2027, 3, 5)
        self.assertEqual(self.cases.get(1)["answer_by"], None)
        self.assertNotIn("Letters that explain", self.as_("complaints").get("/approvals").text)

    def test_cover_for_the_complaints_manager(self):
        self.on(2027, 3, 1)
        self.as_("complaints").post("/away", data={"who": "complaints", "away": "yes"})
        self.assertIn("CMP-0001", self.as_("headservice").get("/approvals").text)
        self.assertEqual(self.post("headservice", "delay", reason=DELAYS[2]).status_code, 200)
        self.assertEqual(self.case()["delay_sent"], date(2027, 3, 1))

    def test_a_complaint_about_the_complaints_manager(self):
        self.post("complaints", "involved", involved=["complaints"])
        self.on(2027, 3, 1)
        self.assertIn(ANOTHER_NEEDED, self.as_("complaints").get("/").text)
        self.assertIn(NOT_YOURS, self.post("complaints", "delay", reason=DELAYS[0]).text)

    def test_the_fixed_letters_say_nothing_about_a_hold(self):
        for reason in DELAYS:
            letter = self.cases.letters.delay(self.case(), reason)
            self.assertIsNone(NEVER.search(letter) or ABOUT_A_HOLD.search(letter))

    # Keeping the client informed

    def test_reminder_every_2_weeks(self):
        """P3-LOG-09"""
        self.handled()
        reminder = "Please update the client. The complaint arrived 14 days ago"
        self.on(2027, 1, 17)
        self.assertNotIn("Please update", self.as_("handler1").get("/").text)
        self.on(2027, 1, 18)
        self.assertIn(reminder, self.as_("handler1").get("/").text)
        self.assertNotIn("Please update", self.as_("handler2").get("/").text)
        self.assertIn(NOT_HANDLER, self.post("complaints", "client-told", words="Hello").text)
        self.assertIn("Please write what you told", self.post("handler1", "client-told", words=" ").text)
        self.post("handler1", "client-told", words="I called. We are waiting for the bank.")
        self.assertNotIn("Please update", self.as_("handler1").get("/").text)
        self.assertEqual(self.case()["update_by"], date(2027, 2, 1))
        self.assertIn("We are waiting for the bank", self.steps())
        self.on(2027, 2, 1)
        self.assertIn("Our last update was 14 days ago, on 18 January 2027", self.as_("handler1").get("/").text)

    def test_without_a_handler_the_complaints_manager_is_reminded(self):
        self.on(2027, 1, 18)
        self.assertIn("Please update the client", self.as_("complaints").get("/").text)
        self.assertEqual(self.post("complaints", "client-told", words="I called").status_code, 200)
        self.assertEqual(self.case()["update_by"], date(2027, 2, 1))

    def test_an_update_on_a_closed_day_is_shown_earlier(self):
        """B2: 14 days after 15 March 2027 is Easter Monday, so the last working day before it is Thursday 25 March."""
        self.handled()
        self.on(2027, 3, 15)
        self.post("handler1", "client-told", words="I called")
        self.assertEqual(self.case()["update_by"], date(2027, 3, 25))

    # Happy within 3 working days

    def happy(self, day="2027-01-07", how="By phone: that is fine"):
        return self.post("handler1", "happy", day=day, how=how)

    def test_day_3_and_day_4(self):
        """P3-DEC-08: it arrives on Monday, so day 3 is Thursday."""
        self.handled()
        self.assertIn("Save your decision first", self.happy("2027-01-04").text)
        self.decide("100")
        self.on(2027, 1, 7)
        for day, how, why in (("2027-01-08", "Yes", "after today"), ("2027-01-03", "Yes", "before the complaint arrived"), ("", "Yes", "choose the day"),
                              ("2027-01-07", " ", "how the client told us")):
            self.assertIn(why, self.happy(day, how).text)
        page = self.happy().text
        self.assertIn("This is the short closing letter", page)
        letter = self.case()["decision"]["letter"]
        for words in ("7 January 2027", "happy", "3,223.78 pounds in total", "Financial Ombudsman Service"):
            self.assertIn(words, letter)
        self.assertEqual(Letters.problems(self.cases.letters.check(self.case(), "", letter)), "")
        self.post("handler1", "send")
        self.assertEqual(self.case()["status"], WAITING)
        self.assertIn("CMP-0001", self.as_("headservice").get("/approvals").text)  # the same approver as for the usual letter
        self.on(2027, 1, 8)
        self.approve("headservice")
        self.approve("headcompliance")
        self.assertEqual(self.case()["status"], CLOSED)
        self.assertIn("We have closed your complaint", self.final()[0]["subject"])
        self.assertIn("By phone: that is fine", self.steps())

    def test_on_day_4_it_is_too_late(self):
        self.handled()
        self.decide("100")
        self.on(2027, 1, 8)
        self.assertNotIn("Prepare the short letter", self.as_("handler1").get("/complaints/1").text)
        self.assertIn("was possible until 7 January 2027", self.happy().text)
        self.assertNotIn("happy", self.case()["decision"])

    def test_recorded_on_day_3_but_sent_on_day_4(self):
        self.handled()
        self.decide("100")
        self.on(2027, 1, 7)
        self.happy()
        self.on(2027, 1, 8)
        self.assertIn("was possible until", self.post("handler1", "send").text)
        self.assertEqual(self.case()["status"], WITH_HANDLER)
        self.post("handler1", "write-again")  # the way out: the usual letter
        self.cases.work()
        self.assertIn("This is our final response", self.case()["decision"]["letter"])
        self.post("handler1", "send")
        self.assertEqual(self.case()["status"], WAITING)

    def test_another_amount_needs_the_usual_letter(self):
        """The client was happy with the first amount, not with this one."""
        self.handled()
        self.decide("100")
        self.cases.work()
        self.happy("2027-01-04")
        letter = self.case()["decision"]["letter"]
        self.decide("150", letter=letter)
        self.cases.work()
        self.assertNotIn("happy", self.case()["decision"])
        self.assertIn("This is our final response", self.case()["decision"]["letter"])

    def test_only_the_handler_records_it(self):
        self.handled()
        self.decide("100")
        for name in ("complaints", "handler2", "service"):
            self.assertNotIn("Prepare the short letter", self.post(name, "happy", day="2027-01-04", how="Yes").text)
        self.assertNotIn("happy", self.case()["decision"])

    def test_an_accepted_offer_is_a_promise_to_pay(self):
        self.handled()
        self.decide("100", outcome=OFFER, outcome_reason="Test")
        self.happy("2027-01-04")
        self.assertIn("We will pay you", self.case()["decision"]["letter"])

    # Opening a closed complaint again

    def test_open_again_with_another_handler(self):
        """P3-DEC-09"""
        self.closed()
        first = self.final()[0]["text"]
        self.on(2027, 1, 20)
        for name in ("handler1", "teamleader"):
            self.assertEqual(self.post(name, "open-again", reason="Yes").status_code, 403)
        self.assertIn("Please write why", self.post("complaints", "open-again", reason="").text)
        page = self.post("complaints", "open-again", reason="The client sent new papers").text
        case = self.case()
        self.assertEqual((case["status"], case["handler"], case["decision"], case["first_response"]), (REOPENED, None, None, date(2027, 1, 4)))
        self.assertIn("handled this complaint before it was opened again", page)
        self.assertLess(page.index('<option value="handler2"'), page.index('<option value="handler1"'))
        self.assertIn("A letter that the client already has", page)
        self.assertEqual((case["next"], case["next_day"]), ("Update the client", date(2027, 2, 3)))
        self.handled("handler2")
        self.decide("0", name="handler2", outcome=REJECT, outcome_reason="Test", lost="0", interest="0")
        self.cases.work()
        letter = self.case()["decision"]["letter"]
        self.assertIn("We already agreed to pay you 100 pounds. We are not offering more", letter)
        self.assertIn("within 6 months of 4 January 2027", letter)
        self.assertNotIn("happy with this outcome", self.as_("handler2").get("/complaints/1").text)
        self.post("handler2", "send")
        self.approve("complaints")
        self.assertEqual(self.case()["status"], CLOSED)
        self.assertEqual(len(self.final()), 2)
        self.assertIn(first, [mail["text"] for mail in self.final()])
        self.assertIn("A letter that the client already has", self.as_("complaints").get("/complaints/1").text)

    def test_two_small_payments_need_the_approver_of_both_together(self):
        self.closed("200")
        self.post("complaints", "open-again", reason="More was wrong")
        self.handled("handler2")
        page = self.as_("handler2").get("/complaints/1").text
        self.assertIn("200 pounds was approved for payment before", page)
        self.decide("100", name="handler2", lost="0", interest="0")
        self.cases.work()
        self.assertIn("100 pounds in total", self.case()["decision"]["letter"])
        self.assertIn("comes on top of that", self.case()["decision"]["letter"])
        self.post("handler2", "send")
        self.assertNotIn("CMP-0001", self.as_("teamleader").get("/approvals").text)
        self.assertIn("CMP-0001", self.as_("headservice").get("/approvals").text)
        self.approve("headservice")
        self.assertEqual(self.case()["status"], CLOSED)
        self.assertIn("100 pounds: Approved, for Payments to pay", self.steps())
        self.assertEqual(total(self.case()["decision"]), amount("100", "x"))

    def test_a_reply_after_the_final_letter_goes_to_the_complaints_manager(self):
        self.closed()
        self.model.says["same_matter"] = (True, "{}")
        self.email("I do not agree. CMP-0001", self.client["Main contact"], self.client["Email address"], key="reply")
        self.assertEqual(self.case()["status"], CLOSED)
        words = "The client wrote again after our last letter"
        self.assertIn(words, self.as_("complaints").get("/").text)
        self.as_("handler1").get("/complaints/1")
        self.assertIn(words, self.as_("complaints").get("/").text)  # the handler cannot take the message off the list
        self.assertIn("Open again", self.as_("complaints").get("/complaints/1").text)
        self.assertNotIn(words, self.as_("complaints").get("/").text)

    def test_only_a_closed_complaint_can_be_opened_again(self):
        self.assertIn("not closed", self.post("complaints", "open-again", reason="Yes").text)

    def test_after_the_app_closes(self):
        self.closed()
        self.post("complaints", "open-again", reason="More was wrong")
        self.start()
        self.people = {}
        self.assertEqual((self.case()["status"], self.case()["paid_before"], self.case()["handled_before"]), (REOPENED, "100", "handler1"))


if __name__ == "__main__":
    unittest.main()
