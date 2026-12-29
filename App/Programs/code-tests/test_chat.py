"""A client makes a complaint in the chat. A pretend model takes the place of Gemma."""
import json
import unittest

from helpers import AppTest

from app import chat, reader
from app.cases import BY_AGENT, NOT_MATCHED

STORY = {"about": "My withdrawal was really slow", "happened": "I asked for 2,000 pounds and it took a whole week",
         "when": "Asked on 3 December, got it on 10 December", "product": "Investment Account", "wants": "I want to know why it was late",
         "name": "Owen Prytherch", "client_id": "FW1004"}
QUESTION = {field: question for field, (_, question) in chat.FIELDS.items()}


class ChatTest(AppTest):
    def setUp(self):
        super().setUp()
        self.client = self.browser()
        self.client.post("/chat/start")

    def say(self, text, client=None):
        """Sends a message, and gives the last thing that the chat said."""
        page = (client or self.client).post("/chat", data={"text": text}).text
        return page.split("<strong>Assistant:</strong>")[-1].split("</p>")[0].replace("&#x27;", "'")

    def tell(self, client=None, **changes):
        for text in (STORY | changes).values():
            answer = self.say(text, client)
        return answer

    def test_one_question_at_a_time_then_a_summary(self):
        """P3-INT-04 and P3-INT-05"""
        page = self.client.get("/chat").text
        self.assertIn("I am an AI model, not a person", page)
        self.assertIn("Talk to a person", page)
        fields = list(STORY)
        for field, following in zip(fields, fields[1:]):
            self.assertIn(QUESTION[following], self.say(STORY[field]))
        self.assertIn("Nothing is sent before you confirm it", self.say(STORY["client_id"]))
        page = self.client.get("/chat").text
        for words in STORY.values():
            self.assertIn(words, page)
        self.cases.work()
        self.assertEqual(self.cases.all(), [])  # the client may still close the page
        self.assertIn("We have your complaint", self.client.post("/chat/confirm").text)
        self.client.post("/chat/confirm")
        self.cases.work()
        self.assertEqual(len(self.cases.all()), 1)

    def test_a_detail_that_is_already_there_is_not_asked(self):
        """P3-INT-04"""
        self.model.says["chat_details"] = lambda missing: ({"product": "my pension", "when": "last week", "name": "", "wants": ""}, "{}")
        self.assertIn(QUESTION["happened"], self.say("The money from my pension came late last week, FW1004"))
        self.model.says["chat_details"] = ({}, "{}")
        self.assertIn(QUESTION["wants"], self.say("It took 12 days"))
        self.assertIn(QUESTION["name"], self.say("An apology"))
        self.assertIn("check the summary", self.say("Owen Prytherch"))

    def test_a_long_first_message_already_says_what_happened(self):
        self.assertIn(QUESTION["when"], self.say("I asked for two thousand pounds from my account and it took a whole week to get to me, which is "
                                                 "much slower than what your website says it should be"))

    def test_a_value_that_does_not_look_right_is_still_asked(self):
        self.model.says["chat_details"] = lambda missing: ({"product": "withdrawal", "when": "slow", "name": "slow", "wants": "slow"}, "{}")
        self.say("My withdrawal was really slow")
        self.assertIn(QUESTION["when"], self.say("It took a week"))

    def test_k10_the_chat_says_nothing_about_clients(self):
        """P3-INT-06: the same answer for a real client and for a made-up name."""
        self.model.says["chat_turn"] = ("asks about a client or an account", "{}")
        real = self.say("Is Harriet Colwell a client of yours?")
        other = self.browser()
        other.post("/chat/start")
        self.assertEqual(real, self.say("Is Zebedee Quill a client of yours?", other))
        self.assertIn("I cannot say who is or is not a client", real)

    def test_the_end_is_the_same_for_a_client_and_for_somebody_else(self):
        self.tell()
        known = self.client.post("/chat/confirm").text
        other = self.browser()
        other.post("/chat/start")
        self.tell(other, name="Zebedee Quill", client_id="FW9999")
        unknown = other.post("/chat/confirm").text
        for page in (known, unknown):
            self.assertIn("using the contact details on our record", page)
            self.assertNotIn("CMP-", page)
            self.assertNotIn("owen.prytherch@", page)
        self.assertEqual(self.cases.all()[-1]["status"], NOT_MATCHED)

    def test_k11_danger(self):
        """P3-INT-08: before any other step, and before there is a complaint."""
        self.assertIn("There is no hurry.", self.say("I don't feel safe on my own"))
        self.assertIn("If anyone&#x27;s life may be at risk, please call 999 straight away.", self.client.get("/chat").text)
        leader = self.sign_in("teamleader")
        page = leader.get("/").text
        self.assertIn("Urgent: someone may be in danger. Chat 1", page)
        self.assertEqual(self.sign_in("handler1").post("/chats/1/alert").status_code, 403)
        leader.post("/chats/1/alert")
        self.assertNotIn("Urgent", leader.get("/").text)
        self.tell(happened="It is late")  # the client goes on, and the first answer was already given
        self.client.post("/chat/confirm")
        self.cases.work()
        self.assertEqual(self.cases.all()[0]["danger"], "yes")
        self.assertNotIn("Urgent", leader.get("/").text)  # not a second alert for the same words

    def test_an_alert_that_nobody_acted_on_moves_to_the_complaint(self):
        self.model.says["danger"] = lambda text: ("unclear", "", "{}") if "cope" in text else ("no", "", "{}")
        self.tell(about="I can't really cope")
        leader = self.sign_in("teamleader")
        self.assertIn("Please check soon", leader.get("/").text)
        self.client.post("/chat/confirm")
        page = leader.get("/").text
        self.assertEqual(page.count("Please check soon"), 1)
        self.assertIn("CMP-0001", page)

    def test_a_person_takes_over(self):
        """P3-INT-07: the words, the button, and two failed tries."""
        self.say(STORY["about"])
        self.assertIn("passed this chat to our Customer Services team", self.say("I want a person"))
        second = self.browser()
        second.post("/chat/start")
        second.post("/chat/person")
        third = self.browser()
        third.post("/chat/start")
        self.model.says["chat_turn"] = ("unclear", "{}")
        self.assertIn(QUESTION["about"], self.say("Blub", third))
        self.assertIn("passed this chat", self.say("Blub blub", third))
        self.assertIn("This chat is closed.", third.post("/chat", data={"text": "Hello?"}).text)
        service = self.sign_in("service")
        page = service.get("/").text
        self.assertIn("3 chats.", page)
        self.assertIn(STORY["about"], page)
        self.assertEqual(self.cases.all(), [])
        service.post("/chats/1/passed", data={"choice": "complaint"})
        service.post("/chats/3/passed", data={"choice": "done"})
        self.assertIn("The client wrote nothing in this chat.", service.post("/chats/2/passed", data={"choice": "complaint"}).text)
        self.assertIn("1 chat.", service.get("/").text)
        case = self.cases.all()[0]
        self.assertEqual((case["is_complaint"], case["added_by"]), ("yes", self.staff.get("service")["person"]))
        self.assertEqual(self.sign_in("handler1").post("/chats/2/passed", data={"choice": "done"}).status_code, 403)

    def test_one_good_answer_resets_the_tries(self):
        self.model.says["chat_turn"] = lambda text: ("unclear" if "Blub" in text else "answers", "{}")
        self.say("Blub")
        self.say(STORY["about"])
        self.assertIn(QUESTION["happened"], self.say("Blub"))

    def test_change_a_line_of_the_summary(self):
        self.tell()
        self.assertIn(QUESTION["when"], self.client.post("/chat/change", data={"field": "when"}).text)
        self.say("On 4 December")
        self.assertIn("On 4 December", self.client.get("/chat").text)
        self.assertIn("Please choose what you want to change.", self.client.post("/chat/change", data={"field": "nothing"}).text)

    def test_without_a_client_id(self):
        """The chat asks for one more detail, and the rule for matching a client stays the same (P3-LOG-01)."""
        for client, detail in (("FW2002", "My postcode is SV2 6HB"), (None, "I would rather not say"), ("FW2002", "leonard.ashcombe@mail.example")):
            browser = self.browser()
            browser.post("/chat/start")
            self.assertIn("I need one more detail", self.tell(browser, name="Leonard Ashcombe", client_id="I don't know it"))
            self.say(detail, browser)
            browser.post("/chat/confirm")
            with self.subTest(detail):
                self.assertEqual(self.cases.all()[-1]["client"], client)

    def test_nobody_sees_the_chat_of_somebody_else(self):
        self.say("My secret complaint")
        other = self.browser()
        self.assertNotIn("My secret complaint", other.get("/chat").text)
        other.post("/chat/start")
        self.assertNotIn("My secret complaint", other.get("/chat").text)
        self.assertIn("This chat is closed.", self.browser().post("/chat", data={"text": "Hi"}).text)

    def test_k1_a_simple_complaint_from_the_chat_goes_the_whole_way(self):
        """The answers go to the address on our record, also when somebody else is typing."""
        self.model.says |= {"kind": ("Late payment or transfer", "My withdrawal was really slow", "{}"), "records": (["W017"], "{}"),
                            "verdict": ({"answer": "no mistake", "record": "W017", "rule": "none", "reason": "On time."}, "{}")}
        self.tell()
        self.client.post("/chat/confirm")
        self.cases.work()
        case = self.cases.all()[0]
        self.assertEqual(case["status"], BY_AGENT, case["simple"])
        self.assertEqual(len(self.cases.box.sent_to("owen.prytherch@mail.example")), 2)
        page = self.sign_in("complaints").get("/complaints/1").text
        self.assertIn("Read the whole chat", page)
        self.assertIn(QUESTION["wants"], page)

    def test_when_the_model_stops(self):
        self.say(STORY["about"])
        self.model.stopped = True
        self.assertIn("The chat is not available right now. Please email us, or call us Monday to Friday, 08:30 to 17:30.", self.say("It took a week"))
        self.assertIn("It took a week", self.sign_in("service").get("/").text)  # what the client wrote is not lost
        self.assertIn("The chat is not available right now", self.browser().get("/chat").text)
        self.model.stopped = False
        other = self.browser()
        other.post("/chat/start")
        self.model.stopped = True
        self.say("I want to end it all", other)
        self.assertIn("call 999", other.get("/chat").text)  # the plainest signs are found without the model
        self.assertIn("Urgent: someone may be in danger. Chat 2", self.sign_in("teamleader").get("/").text)

    def test_after_a_crash_between_logging_and_saving_there_is_one_complaint(self):
        """P3-RUN-02"""
        self.tell()
        self.client.post("/chat/confirm")
        with self.cases._open() as db:
            db.execute("UPDATE chats SET state = 'Summary', complaint = NULL")
        self.client.post("/chat/confirm")
        self.assertEqual(len(self.cases.all()), 1)

    def test_long_and_strange_messages(self):
        self.assertIn("less than 2,000 characters", self.client.post("/chat", data={"text": "a" * 2001}).text)
        self.say("<script>alert(1)</script> late")
        self.assertNotIn("<script>alert", self.client.get("/chat").text)
        self.assertIn(QUESTION["happened"], self.client.post("/chat", data={"text": "  "}).text)


class Asking(unittest.TestCase):
    def test_a_detail_must_be_in_the_message(self):
        replies = [{"when": "in March", "name": ""}, {"when": "last week", "name": ""}]
        asked = []

        def send(body):
            asked.append(body)
            return {"message": {"content": json.dumps(replies[len(asked) - 1])}}
        found, _ = reader.Reader(send).chat_details("The money came late last week", ["when", "name"])
        self.assertEqual((found, len(asked)), ({"when": "last week", "name": ""}, 2))

    def test_words_that_ask_for_a_person(self):
        for text in ("I want a person", "Can I talk to someone?", "let me speak to a real person please", "human", "Can I speak with an adviser"):
            self.assertTrue(chat.PERSON.search(text), text)
        for text in ("I spoke to an adviser in May", "Another person got my letter", "A person called me back late", "please could someone ring me",
                     "Nobody called me"):
            self.assertFalse(chat.PERSON.search(text), text)


if __name__ == "__main__":
    unittest.main()
