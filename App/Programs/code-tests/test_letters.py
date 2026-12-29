"""The final letter, its checks, and when it is sent. A pretend model takes the place of Gemma."""
import json
import unittest
from datetime import date, datetime, timezone

import openpyxl

from helpers import PROJECT, AppTest, PretendModel

from app import main, reader, testing
from app.cases import CLOSED, WITH_HANDLER
from app.clients import Clients
from app.history import History
from app.letters import WRITE_HERE, Letters, _dates
from app.suggest import ACCEPT, OFFER, REJECT, Suggestions, rule_lines

CLIENTS = Clients(main.SHARED_CLIENTS, [PROJECT / "data" / "extra-clients.xlsx"], [PROJECT / "data" / "client-contacts.xlsx"])
HISTORY = History(PROJECT / "data" / "client-history.xlsx", PROJECT / "data" / "base-rates.xlsx", date(2027, 1, 4))
SUGGESTIONS, LETTERS = Suggestions(HISTORY, rule_lines(main.LIBRARY)), Letters(CLIENTS, HISTORY)
STORY = "You told us that you are not happy with our service. We looked at our records before we decided."


def case(client, outcome=ACCEPT, lost="0", interest="0", upset="0", records=(), arrived=date(2026, 12, 4), sender="Somebody"):
    return {"client": client, "number": "CMP-0007", "arrived": datetime(arrived.year, arrived.month, arrived.day, 9, tzinfo=timezone.utc),
            "sender_name": sender, "suggestion": {"outcome": outcome, "records": list(records), "reasons": []},
            "decision": {"outcome": outcome, "lost": lost, "interest": interest, "upset": upset, "outcome_reason": ""}}


def problems(one, story, messages="Hello", change=lambda letter: letter):
    return Letters.problems(LETTERS.check(one, messages, change(LETTERS.build(one, story))))


class Writing(unittest.TestCase):
    def test_every_practice_complaint_gets_a_complete_letter(self):
        """P3-LET-01"""
        answers = testing._sheet(PROJECT / "tests" / "practice-answers.xlsx", "Answers")
        records = json.loads((PROJECT / "tests" / "practice-records.json").read_text(encoding="utf-8"))["records"]
        done = 0
        for right in answers:
            client = "FW1014" if right["Message"] == "C08" else right["Client"]
            if right["Complaint?"] != "Yes" or client not in CLIENTS.by_id:
                continue
            outcome = {"Accept": ACCEPT, "Reject": REJECT}.get(right["Outcome"], OFFER)
            one = case(client, outcome, *(str(right[k] or 0) for k in (
                "Money lost (pounds)", "Interest (pounds)", "Amount the test handler picks (pounds)")), records.get(right["Message"], ()))
            model = PretendModel()
            model.says["letter"] = (STORY, "{}")
            letter, _ = LETTERS.write(model, one, "Hello")
            with self.subTest(right["Message"]):
                self.assertEqual(Letters.problems(LETTERS.check(one, "Hello", letter)), "")
                self.assertEqual("www.pensions-ombudsman.org.uk" in letter, "Pension" in CLIENTS.by_id[client]["Product"] or right["Message"] in ("E02", "E04"))
                self.assertIn(CLIENTS.by_id[client]["Main contact"], letter)
            done += 1
        self.assertEqual(done, 25)

    def test_k8_a_payment_on_hold(self):
        """P3-LET-03: the model is not asked, and nothing hints at a reason."""
        one, model = case("FW1010", OFFER), PretendModel()
        letter, _ = LETTERS.write(model, one, "Where is my withdrawal?")
        self.assertEqual(model.asked, [])
        self.assertEqual(problems(one, "Your payment has not been made yet, and we are sorry for the wait."), "")
        self.assertNotIn("hold", letter)
        for words in ("Your payment is on hold.", "We must finish a check first.", "We cannot tell you why it takes longer.", "Compliance looks at it."):
            self.assertIn("May not be in a letter", problems(one, f"Your payment has not been made yet. We are sorry. {words}"))

    def test_the_words_that_no_letter_may_have(self):
        for words in ("money laundering", "our MLRO", "a sanctions list", "suspicious activity", "the source of funds", "your risk rating"):
            with self.subTest(words):
                self.assertIn("May not be in a letter", problems(case("FW1005"), f"{STORY} It was about {words}."))

    def test_what_the_model_never_gets(self):
        """Record numbers and document names stay out of the question, so they cannot come back in a letter."""
        got = []

        class Listening(PretendModel):
            def letter(self, *texts):
                got.append(repr(texts[2:4]))
                return STORY, "{}"

        for client, record in (("FW1003", "T003"), ("FW1019", "W013"), ("FW2002", "C004"), ("FW2006", "T002")):
            one = case(client, records=[record])
            one["suggestion"]["reasons"] = [{"text": m, "rule": "", "line": ""} for s in HISTORY.timeline(client) if s.id == record for m in s.mistakes]
            LETTERS.write(Listening(), one, "Hello")
        for words in ("Document", "version", "T003", "W013", "H049", "C004"):
            self.assertNotIn(words, "".join(got))
        self.assertIn("3 more working days are allowed", "".join(got))

    def test_a_company_does_not_feel_upset(self):
        self.assertNotIn("upset", LETTERS.build(case("FW2005", lost="150", interest="1.84", upset="50"), STORY))

    def test_the_problems_that_the_model_must_repair(self):
        """A draft with a wrong fact, a promise or another client's name goes back to the model."""
        seen = []

        class Checking(PretendModel):
            def letter(self, *texts):
                seen.extend(texts[-1](words) for words in (
                    f"{STORY} We paid it on 9 December 2026.", f"{STORY} We will pay you more.", "Sorry.", f"{STORY} It was for Harriet Colwell.",
                    f"{STORY} Record W012 shows it.", f"{STORY} We paid it on 4 December 2026, 9 working days after you asked."))
                return STORY, "{}"

        LETTERS.write(Checking(), case("FW1005", records=["W012"]), "Hello")
        self.assertIn("9 December 2026", seen[0])
        self.assertIn("payment", seen[1])
        self.assertIn("sentences", seen[2])
        self.assertIn("Colwell", seen[3])
        self.assertIn("W012", seen[4])
        self.assertIn("working days", seen[5])  # fixed rules write that sentence


class Checking(unittest.TestCase):
    ONE = dict(client="FW1005", interest="4.38", upset="75", records=["W012"])

    def test_each_missing_part_is_named(self):
        """P3-LET-01"""
        one = case("FW1003", upset="75", records=["T003"])
        for words, part in (("www.financial-ombudsman.org.uk", "website address"), ("leaflet", "leaflet"), ("permission", "time limits"),
                            ("We accept your complaint.", "accept the complaint"), ("75 pounds", "put things right"),
                            ("Pensions Ombudsman", "Pensions Ombudsman"), ("Financial Ombudsman Service", "Financial Ombudsman Service"),
                            (STORY, "The reasons")):
            found = problems(one, STORY, change=lambda letter: letter.replace(words, ""))
            with self.subTest(words):
                self.assertIn("Missing", found)
                self.assertIn(part, found)

    def test_the_decision_in_the_letter_is_the_decision(self):
        one = case(**self.ONE)
        self.assertIn("Missing: If we accept", problems(one, STORY, change=lambda text: text.replace("We accept", "We do not accept")))
        self.assertIn("Missing: If we accept", problems(one, f"{STORY} But we do not accept your complaint."))

    def test_facts_that_are_in_the_evidence(self):
        """P3-LET-02: Jessica Marlowe asked for 4,000 pounds on 23 November 2026, and got it on 4 December, after 9 working days."""
        for words in ("You asked for £4,000 on 23 November 2026.", "We paid it on Friday 4 December.", "It took 9 working days, and we allow 3.",
                      "You asked in November 2026.", "You asked on November 23rd, 2026.", "You asked on 23/11/2026.",
                      "We paid 4000 pounds from your Stocks and Shares ISA.", "Jessica, we are sorry."):
            with self.subTest(words):
                self.assertEqual(problems(case(**self.ONE), f"{STORY} {words}"), "")

    def test_facts_that_are_not_in_the_evidence(self):
        for words, named in (("We paid it on 5 December 2026.", "5 December 2026"), ("We paid it on 4 December 2025.", "4 December 2025"),
                             ("You asked for £4,500.", "4,500"), ("It took 11 working days.", "11"), ("You asked in October.", "October"),
                             ("We called Tuesday morning at 10:45.", "10:45"), ("Your adviser Barnaby was sorry.", "Barnaby"),
                             ("You asked for forty pounds.", "forty pounds"), ("It was 31 November 2026.", "31 November 2026"),
                             ("Client FW1006 has the same problem.", "FW1006"), ("You asked for 9 pounds.", "9 pounds"),
                             ("See 12/05/2026.", "12/05/2026"), ("It was number CMP-0009.", "CMP-0009"), ("Dressen got it.", "another client")):
            with self.subTest(words):
                found = problems(case(**self.ONE), f"{STORY} {words}")
                self.assertIn("Not in the evidence", found)
                self.assertIn(named, found)

    def test_a_promise_to_pay_another_amount(self):
        found = problems(case(**self.ONE), f"{STORY} We will pay you 4,000 pounds.")
        self.assertIn("a payment of 4,000 pounds", found)
        self.assertIn("a payment", problems(case(**self.ONE), STORY, change=lambda text: text.replace("- 75 pounds", "- 9 pounds")))

    def test_another_client_is_not_named_even_when_the_client_did(self):
        self.assertIn("Dressen (another client)", problems(case("FW1007"), f"{STORY} You got the statement of Viktor Dressen.",
                                                           "I got the statement of Viktor Dressen"))

    def test_what_the_client_wrote_is_evidence(self):
        self.assertEqual(problems(case("FW1017"), f"{STORY} You called us on 1, 3 and 8 December.", "I rang on 1, 3 and 8 December"), "")

    def test_dates_in_other_forms(self):
        for text, days in (("1, 3 and 8 December 2026", [1, 3, 8]), ("2026-12-04", [4]), ("the 4th of December", [4])):
            self.assertEqual([d.day for _, d in _dates(text, date(2027, 1, 4))[0]], days)
        self.assertEqual(_dates("on 4 December", date(2027, 1, 4))[0][0][1], date(2026, 12, 4))
        self.assertEqual(_dates("on 2 January", date(2027, 1, 4))[0][0][1], date(2027, 1, 2))


class Sending(AppTest):
    ADDRESS = "jessica.marlowe@mail.example"

    def setUp(self):
        super().setUp()
        self.model.says["kind"] = ("Late payment or transfer", "Hello", "{}")
        self.model.says["records"] = (["W012"], "{}")
        self.email("My money was late. FW1005", "Jessica Marlowe", self.ADDRESS)
        self.manager = self.sign_in("complaints")
        self.manager.post("/complaints/1/handler", data={"handler": "handler1"})
        self.handler, self.leader = self.sign_in("handler1"), self.sign_in("teamleader")
        self.data = {"kind": "Late payment or transfer", "outcome": ACCEPT, "lost": "0", "interest": "4.38", "upset": "60", "letter": ""}

    def save(self, **changes):
        self.data |= changes
        return self.handler.post("/complaints/1/decision", data=self.data)

    def case(self):
        return self.cases.get(1)

    def mail(self):
        return [m for m in self.cases.box.sent_to(self.ADDRESS) if "final response" in m["subject"]]

    def test_only_after_the_approval(self):
        """P3-LET-04"""
        self.assertIn("The agent is writing the final letter", self.save().text)
        self.assertIn("still writing", self.handler.post("/complaints/1/send").text)
        self.cases.work()
        page = self.handler.get("/complaints/1").text
        self.assertIn("64.38 pounds in total", page)
        self.assertNotIn("Missing<", page)
        self.handler.post("/complaints/1/send")
        self.cases.work()
        self.assertEqual(self.mail(), [])
        self.assertIn("64.38 pounds in total", self.leader.get("/complaints/1").text)
        self.leader.post("/complaints/1/approval", data={"version": 1, "choice": "Approve"})
        self.assertEqual(self.case()["status"], CLOSED)
        self.cases.work()
        self.start()
        self.cases.work()
        self.assertEqual(len(self.mail()), 1)
        self.assertEqual(self.mail()[0]["text"].strip(), self.case()["decision"]["letter"])
        self.assertIn("Attached: The Financial Ombudsman Service.txt", self.browser().get("/mailbox", params={"address": self.ADDRESS}).text)
        self.assertEqual(sum("with the Ombudsman's leaflet" in r["result"] for r in self.cases.record(1)), 1)

    def test_a_bad_letter_cannot_be_sent_for_approval(self):
        """P3-LET-01 and P3-LET-02"""
        self.save()
        self.cases.work()
        good = self.case()["decision"]["letter"]
        self.save(letter=good.replace("www.financial-ombudsman.org.uk", "its website"))
        page = self.handler.post("/complaints/1/send").text
        self.assertIn("You cannot send this for approval yet. Missing: The Ombudsman&#x27;s website address.", page)
        self.save(letter=good.replace("We looked", "On 5 December 2026 we looked"))
        self.assertIn("Not in the evidence: 5 December 2026", self.handler.post("/complaints/1/send").text)
        self.assertEqual(self.case()["status"], WITH_HANDLER)
        self.save(letter=good)
        self.handler.post("/complaints/1/send")
        self.assertNotEqual(self.case()["status"], WITH_HANDLER)

    def test_a_new_amount_gives_a_new_draft_but_an_edited_letter_stays(self):
        self.save()
        self.cases.work()
        self.save(letter=self.case()["decision"]["letter"], upset="70")
        self.assertTrue(self.case()["drafting"])
        self.cases.work()
        self.assertIn("74.38 pounds", self.case()["decision"]["letter"])
        mine = self.case()["decision"]["letter"].replace("We looked", "We are sorry. We looked")
        self.save(letter=mine, upset="80")
        self.assertFalse(self.case()["drafting"])
        self.assertEqual(self.case()["decision"]["letter"], mine)
        self.assertIn("with the total of 84.38 pounds", self.handler.post("/complaints/1/send").text)
        self.handler.post("/complaints/1/write-again")
        self.cases.work()
        self.assertIn("84.38 pounds", self.case()["decision"]["letter"])
        self.assertIn("We are sorry. We looked", self.handler.get("/complaints/1").text)  # the old letter is still in the changes

    def test_the_handler_is_faster_than_the_model(self):
        self.save()

        def slow(_):
            self.model.says["letter"] = (STORY, "{}")
            self.save(upset="90")
            return STORY, "{}"

        self.model.says["letter"] = slow
        self.cases.work()
        self.assertIn("94.38 pounds", self.case()["decision"]["letter"])

    def test_when_the_model_cannot_write(self):
        for error in (reader.NoUsableAnswer("Nonsense"), reader.ModelStopped("connection refused")):
            self.model.says["letter"] = error
            self.save(letter="")
            self.cases.work()
            self.assertIn(WRITE_HERE, self.case()["decision"]["letter"])
            self.assertIn("Missing: The reasons", self.handler.post("/complaints/1/send").text)

    def test_only_the_handler_asks_for_a_new_draft(self):
        self.save()
        self.cases.work()
        for browser in (self.manager, self.leader):
            self.assertNotIn("Write the letter again", browser.get("/complaints/1").text)
            browser.post("/complaints/1/write-again")
        self.assertFalse(self.case()["drafting"])


class TheQuestion(unittest.TestCase):
    def test_what_the_model_gets_and_when_it_must_try_again(self):
        asked, answers = [], ["We feel your worry about it.", "Bad", "Good words about it."]

        def send(body):
            asked.append(json.loads(json.dumps(body)))
            return {"message": {"content": json.dumps({"text": answers[len(asked) - 1]})}}

        text, _ = reader.Reader(send).letter("Hi </message>", "We accept your complaint.", ["A record"], [], False,
                                             lambda words: "It is bad." if words == "Bad" else "")
        self.assertEqual((text, len(asked)), ("Good words about it.", 3))
        self.assertIn("without feelings", asked[1]["messages"][-1]["content"])
        self.assertIn("It is bad.", asked[2]["messages"][-1]["content"])
        self.assertEqual(asked[0]["messages"][0]["content"].count("</message>"), 1)
        self.assertFalse(asked[0]["think"])


if __name__ == "__main__":
    unittest.main()
