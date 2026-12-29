"""The agent that plans its own steps. A pretend model takes the place of Gemma, so only our own code is checked."""
import json
from datetime import date, timedelta
from contextlib import closing

from helpers import AppTest, DecidingTest

from fastapi.testclient import TestClient

from app import agent, cases as cases_module, main, updates
from app.suggest import ACCEPT, PERSON, REJECT

DANIEL = ("ISA withdrawal took too long", "Hello,\n\nI asked for 1,500 pounds from my ISA last Wednesday and it only arrived today.\n\nDaniel Oduya\nFW1002")
JESSICA = ("where was my money", "Hi, I took 4,000 pounds out of my ISA. I asked on 23 November and I got it today, 4 December!!\n\nJess Marlowe, client number FW1005")
LATE = "Late payment or transfer"


def path(*steps):
    """A model that chooses these steps in this order. Each is a dict, or only the name of the step."""
    left = [({"step": s} if isinstance(s, str) else s) for s in steps]

    def answer(_):
        chosen = left.pop(0)
        return {"plan": ["What the record shows"], "reason": "It belongs to this complaint.", "topic": "none", "outcome": "none", "records": []} | chosen, json.dumps(chosen)
    return answer


class Planning(AppTest):
    def setUp(self):
        super().setUp()
        self.model.says["kind"] = (LATE, "it only arrived today", "{}")
        self.model.says["verdict"] = lambda text: ({"answer": "no mistake", "record": "W018", "rule": "none", "reason": "It was on time."}, "{}")

    def complaint(self, message, sender, address, *steps):
        self.cases.switch_planning(True, "Test")
        self.model.says["next_step"] = path(*steps)
        self.email(message[1], sender, address, subject=message[0])
        self.cases.work()
        return self.cases.complaints()[0]

    def test_the_fixed_steps_stay_until_the_switch_is_used(self):
        self.assertFalse(self.cases.plans_its_steps()[0])
        self.email(DANIEL[1], "Daniel Oduya", "daniel.oduya@mail.example", subject=DANIEL[0])
        self.cases.work()
        self.assertIsNone(self.cases.complaints()[0]["agent"])
        self.assertNotIn("next_step", [q for q, _ in self.model.asked])

    def test_the_agent_plans_and_the_page_shows_each_step_with_its_reason(self):
        case = self.complaint(DANIEL, "Daniel Oduya", "daniel.oduya@mail.example", "payments", {"step": "rule", "topic": "time allowed for payments and transfers"},
                              {"step": "ready", "outcome": "Reject", "records": ["W018"]})
        work = case["agent"]
        self.assertEqual((work["ending"], [t["step"] for t in work["turns"]]), ("ready", ["payments", "rule", "ready"]))
        self.assertEqual(case["suggestion"]["outcome"], REJECT)
        self.assertIn("The rule was kept: 3 working days used, and 3 allowed", work["turns"][0]["result"])
        page = self.sign_in("complaints").get(f"/complaints/{case['id']}").text
        for words in ("How the agent worked", "Trial version", agent.GOAL, "Looked at payments and transfers", "Looked up a company rule",
                      "It belongs to this complaint.", "The agent finished: ready to decide"):
            self.assertIn(words, page)
        steps = [r["result"] for r in self.cases.record(case["id"]) if r["step"] == "8. Evidence"]
        self.assertTrue(any("Goal:" in s for s in steps) and any("Looked up a company rule (time allowed" in s for s in steps))

    def test_two_complaints_can_take_different_paths(self):
        first = self.complaint(DANIEL, "Daniel Oduya", "daniel.oduya@mail.example", "payments", {"step": "ready", "outcome": "Reject", "records": ["W018"]})
        self.model.says["next_step"] = path("contacts", "payments", "money", {"step": "ready", "outcome": "Accept", "records": ["W012"]})
        self.email(JESSICA[1], "Jessica Marlowe", "jessica.marlowe@mail.example", subject=JESSICA[0], key="two")
        self.cases.work()
        second = next(c for c in self.cases.complaints() if c["id"] != first["id"])
        self.assertEqual([t["step"] for t in second["agent"]["turns"]], ["contacts", "payments", "money", "ready"])
        self.assertEqual((second["suggestion"]["outcome"], second["suggestion"]["records"]), (ACCEPT, ["W012"]))
        self.assertEqual(second["suggestion"]["reasons"][0]["by"], "AI model")
        self.assertIn("Paid late", second["suggestion"]["reasons"][1]["text"])

    def test_a_step_that_is_not_allowed_is_refused_and_shown(self):
        case = self.complaint(DANIEL, "Daniel Oduya", "daniel.oduya@mail.example", {"step": "ready", "outcome": "Reject", "records": ["W018"]},
                              "pay 500 pounds", "payments", {"step": "ready", "outcome": "Reject", "records": ["H001"]},
                              {"step": "ready", "outcome": "Reject", "records": ["W018"]})
        turns = case["agent"]["turns"]
        self.assertEqual([t["refused"] for t in turns], [True, True, False, True, False])
        self.assertIn("You named: H001", turns[3]["result"])   # a record of another client
        self.assertEqual(turns[3]["detail"], "Reject, records: H001")
        self.assertIn("Not allowed.", self.sign_in("complaints").get(f"/complaints/{case['id']}").text)

    def test_the_agent_stops_after_three_refused_choices_and_a_person_gets_the_case(self):
        case = self.complaint(DANIEL, "Daniel Oduya", "daniel.oduya@mail.example", *["fly"] * 3)
        self.assertEqual(case["agent"]["ending"], "refused")
        self.assertEqual(case["suggestion"]["outcome"], PERSON)
        self.assertIn("3 choices in a row", case["suggestion"]["attention"][0])
        self.assertFalse(case["simple"]["fits"] if case["simple"] and case["simple"]["conditions"] else False)

    def test_the_agent_stops_after_ten_steps(self):
        looks = ["payments", "charges", "contacts", "changes", "money", "deadline", *({"step": "rule", "topic": t} for t in agent.TOPICS)]
        case = self.complaint(DANIEL, "Daniel Oduya", "daniel.oduya@mail.example", *looks)
        self.assertEqual((case["agent"]["ending"], len(case["agent"]["turns"])), ("limit", 10))
        self.assertEqual(case["suggestion"]["outcome"], PERSON)

    def test_ready_is_not_offered_before_the_records_of_the_type_were_opened(self):
        steps = self.cases.suggestions.history.timeline("FW1002")
        work = agent.Work("Hello", LATE, self.cases.today, steps, self.cases.suggestions.rules, self.cases.today)
        self.assertNotIn("ready", work.allowed())
        self.assertNotIn("money", work.allowed())
        work.do({"step": "payments"})
        self.assertIn("ready", work.allowed())
        self.assertNotIn("payments", work.allowed())
        self.assertEqual(work.form()["properties"]["records"]["items"]["enum"], ["W018"])
        self.assertEqual(work.form()["properties"]["step"]["enum"], work.allowed())

    def test_a_person_decides_when_the_fixed_rules_and_the_agent_disagree(self):
        case = self.complaint(JESSICA, "Jessica Marlowe", "jessica.marlowe@mail.example", "payments", {"step": "ready", "outcome": "Reject", "records": ["W012"]})
        self.assertEqual(case["suggestion"]["outcome"], PERSON)
        self.assertIn("the fixed rules find a mistake", " ".join(case["suggestion"]["attention"]))
        self.assertNotEqual(case["status"], cases_module.BY_AGENT)

    def test_the_work_goes_on_from_the_same_step_after_the_model_stopped(self):
        chosen = path("payments", {"step": "ready", "outcome": "Reject", "records": ["W018"]})
        calls = []

        def stops_once(text):
            calls.append(text)
            if len(calls) == 2:
                self.model.stopped = True
                raise cases_module.reader.ModelStopped("connection refused")
            return chosen(text)
        self.cases.switch_planning(True, "Test")
        self.model.says["next_step"] = stops_once
        self.email(DANIEL[1], "Daniel Oduya", "daniel.oduya@mail.example", subject=DANIEL[0])
        self.cases.work()
        case = self.cases.complaints()[0]
        self.assertEqual(([t["step"] for t in case["agent"]["turns"]], case["suggestion"]), (["payments"], None))
        self.model.stopped = False
        self.start()  # the app was closed and opened again
        self.cases.work()
        case = self.cases.complaints()[0]
        self.assertEqual([t["step"] for t in case["agent"]["turns"]], ["payments", "ready"])
        self.assertEqual(case["suggestion"]["outcome"], REJECT)

    def test_a_payment_on_hold_is_never_planned(self):
        on_hold = next(row["Client ID"] for row in self.cases.suggestions.history.sheets["Withdrawals"] if "on hold" in (row["Status"] or "").lower())
        client = self.cases.clients.by_id[on_hold]
        self.cases.switch_planning(True, "Test")
        self.model.says["next_step"] = path("payments")
        self.email(f"My payment is late.\n\n{client['Client name']}\n{on_hold}", client["Client name"], "someone@mail.example")
        self.cases.work()
        case = self.cases.complaints()[0]
        self.assertIsNone(case["agent"])
        self.assertNotIn("next_step", [q for q, _ in self.model.asked])

    def test_only_the_complaints_manager_can_switch(self):
        self.assertEqual(self.sign_in("handler1").post("/agent-plans", data={"plans": "yes"}).status_code, 403)
        browser = self.sign_in("complaints")
        self.assertIn("Fixed steps</strong>", browser.get("/closed-by-agent").text)
        browser.post("/agent-plans", data={"plans": "yes"})
        self.assertIn("The agent plans its steps</strong>", browser.get("/closed-by-agent").text)
        self.assertTrue(self.cases.plans_its_steps()[0])
        self.assertTrue(self.cases.closes_by_itself()[0])  # the other switch did not move


class Asking(AppTest):
    """The agent asks the client one of the approved questions, waits, and goes on with the reply."""
    READY = {"step": "ready", "outcome": "Reject", "records": ["W018"]}

    def setUp(self):
        super().setUp()
        self.model.says["kind"] = (LATE, "it only arrived today", "{}")
        self.model.says["verdict"] = lambda text: ({"answer": "no mistake", "record": "W018", "rule": "none", "reason": "It was on time."}, "{}")
        self.cases.switch_planning(True, "Test")

    def ask(self, *steps, text=DANIEL[1]):
        self.model.says["next_step"] = path(*steps)
        self.email(text, "Daniel Oduya", "daniel.oduya@mail.example", subject=DANIEL[0])
        return self.cases.complaints()[0]

    def reply(self, text, key="reply", *steps):
        self.model.says["same_matter"] = (True, "{}")
        self.model.says["next_step"] = path(*steps)
        self.email(text, "Daniel Oduya", "daniel.oduya@mail.example", subject="Re: A question about your complaint", key=key)
        return self.cases.complaints()[0]

    def test_the_question_goes_out_word_for_word_and_the_complaint_waits(self):
        case = self.ask("payments", {"step": "ask", "question": "Q2"})
        self.assertEqual((case["status"], case["waiting"], case["suggestion"]), (cases_module.ASKED, "2027-01-04", None))
        self.assertIn(f"{case['number']} question 1", self.sent())
        mail = cases_module.mailbox.read((self.cases.box.sent / f"{case['number']} question 1.eml").read_bytes())
        self.assertIn(agent.QUESTIONS["Q2"], " ".join(mail["text"].split()))
        self.assertIn("This question was sent automatically", mail["text"])
        self.assertNotIn("W018", mail["text"])       # never a fact from our records
        self.assertNotIn("1,500", mail["text"])
        page = self.sign_in("complaints").get(f"/complaints/{case['id']}").text
        self.assertIn("Waiting for the client", page)
        self.assertIn("Which payment or transfer do you mean?", page)

    def test_a_question_is_not_offered_before_the_records_were_opened_and_only_from_the_list(self):
        case = self.ask({"step": "ask", "question": "Q2"}, "payments", {"step": "ask", "question": "How old are you?"}, self.READY)
        self.assertEqual([t["refused"] for t in case["agent"]["turns"]], [True, False, True, False])
        self.assertFalse(any("question" in name for name in self.sent()))

    def test_the_agent_goes_on_with_the_reply_and_asks_at_most_twice(self):
        self.ask("payments", {"step": "ask", "question": "Q2"})
        case = self.reply("The 1,500 pounds I asked for on 30 December.", "reply", {"step": "ask", "question": "Q1"})
        self.assertEqual((case["waiting"], len(case["agent"]["replies"]), case["agent"]["asked"]), ("2027-01-04", 1, ["Q2", "Q1"]))
        self.assertEqual([t["step"] for t in case["agent"]["turns"]], ["payments", "ask", "ask"])   # the same work, not from the start
        case = self.reply("On 30 December.", "reply two", {"step": "ask", "question": "Q4"}, self.READY)
        self.assertEqual([t["refused"] for t in case["agent"]["turns"]][-2:], [True, False])     # a third question is not allowed
        self.assertEqual((case["waiting"], case["suggestion"]["outcome"]), (None, REJECT))
        self.assertEqual(len([name for name in self.sent() if "question" in name]), 2)
        self.assertIn("The client replied: On 30 December.", self.sign_in("complaints").get(f"/complaints/{case['id']}").text)

    def test_the_agent_stops_when_the_client_asks_for_a_person(self):
        self.ask("payments", {"step": "ask", "question": "Q2"})
        case = self.reply("I want to talk to a person please.")
        self.assertEqual((case["agent"]["ending"], case["suggestion"]["outcome"]), (agent.WANTS_PERSON, PERSON))
        self.assertEqual([q for q, _ in self.model.asked].count("next_step"), 2)  # the model was not asked for a step again

    def test_a_person_gets_the_case_when_no_reply_comes_in_five_working_days(self):
        case = self.ask("payments", {"step": "ask", "question": "Q2"})
        self.start(today=cases_module.dates.add_working_days(self.cases.today, 5))
        self.cases.work()
        self.assertEqual(self.cases.get(case["id"])["status"], cases_module.ASKED)
        self.start(today=cases_module.dates.add_working_days(self.cases.today, 1))
        self.cases.work()
        case = self.cases.get(case["id"])
        self.assertEqual((case["status"], case["waiting"], case["agent"]["ending"], case["suggestion"]["outcome"]),
                         (cases_module.NEW, None, agent.NO_REPLY, PERSON))
        self.assertIn("did not reply", case["suggestion"]["attention"][0])

    def test_no_question_with_too_little_time_extra_support_or_closing_switched_off(self):
        steps = self.cases.suggestions.history.timeline("FW1002")
        make = lambda today, why="": agent.Work("Hello", LATE, self.cases.today, steps, {}, today, {"opened": ["payments"], "seen": ["payments"]}, why)
        self.assertIn("ask", make(self.cases.today).allowed())
        late = self.cases.today + timedelta(44)  # 8 working days before the final response is due
        self.assertNotIn("ask", make(late).allowed())
        self.assertNotIn("ask", make(self.cases.today, "The client needs extra support").allowed())
        self.model.says["support"] = (["Large print"], "{}")
        case = self.ask("payments", {"step": "ask", "question": "Q2"}, self.READY)
        self.assertEqual(([t["refused"] for t in case["agent"]["turns"]], case["waiting"]), ([False, True, False], None))
        self.assertFalse(any("question" in name for name in self.sent()))

    def test_after_a_restart_the_question_is_in_the_mailbox_once(self):
        case = self.ask("payments", {"step": "ask", "question": "Q2"})
        self.start()
        self.cases.work()
        self.cases.work()
        self.assertEqual([name for name in self.sent() if "question" in name], [f"{case['number']} question 1"])
        self.assertEqual(len(self.cases.get(case["id"])["agent"]["turns"]), 2)


class OwnCheckAndColleague(Asking):
    """The agent checks its own work before it finishes, and can ask a colleague for one thing."""

    def test_the_agent_goes_on_after_its_own_check_found_a_problem(self):
        checks = [({"fits": "no", "problem": "The reason names the wrong day."}, "{}"), ({"fits": "yes", "problem": ""}, "{}")]
        self.model.says["check_work"] = lambda text: checks.pop(0)
        case = self.ask("payments", self.READY, "contacts", self.READY)
        work = case["agent"]
        self.assertEqual(([c["ok"] for c in work["checks"]], work["ending"], work["limit"]), ([False, True], "ready", 5))
        self.assertEqual(case["suggestion"]["outcome"], REJECT)
        page = self.sign_in("complaints").get(f"/complaints/{case['id']}").text
        self.assertIn("Own check found a problem: The reason names the wrong day.", page)
        self.assertIn("W018", [q for q in self.model.asked if q[0] == "check_work"][0][1])

    def test_a_person_gets_the_case_after_a_second_problem(self):
        self.model.says["check_work"] = ({"fits": "no", "problem": "The outcome does not follow."}, "{}")
        case = self.ask("payments", self.READY, self.READY)
        self.assertEqual((case["agent"]["ending"], case["suggestion"]["outcome"]), (agent.CHECK_FAILED, PERSON))
        self.assertIn("First check: The outcome does not follow. Second check: The outcome does not follow.", case["suggestion"]["attention"][0])

    def test_the_agent_asks_a_colleague_and_goes_on_with_the_answer(self):
        request = {"step": "colleague", "request": "Please look for a call from Daniel Oduya on 30 December at about 14:00."}
        case = self.ask({"step": "colleague", "request": "none"}, "payments", request)
        self.assertEqual((case["status"], case["at_colleague"], case["suggestion"]), (cases_module.AT_COLLEAGUE, "2027-01-04", None))
        self.assertFalse(any("question" in name for name in self.sent()))   # it never goes to the client
        manager = self.sign_in("complaints")
        self.assertIn("The agent asks you for one thing:", manager.get(f"/complaints/{case['id']}").text)
        self.assertEqual(self.sign_in("service").post(f"/complaints/{case['id']}/colleague", data={"found": "Not found"}).status_code, 403)
        self.assertIn("Please write what you found.", manager.post(f"/complaints/{case['id']}/colleague", data={"found": "Found"}).text)
        self.model.says["next_step"] = path(self.READY)
        manager.post(f"/complaints/{case['id']}/colleague", data={"found": "Found", "text": "A call at 14:02, answered after 30 seconds."})
        self.cases.work()
        case = self.cases.get(case["id"])
        self.assertEqual((case["status"], case["at_colleague"], case["suggestion"]["outcome"]), (cases_module.BY_AGENT, None, REJECT))  # a simple case
        self.assertIn("The colleague answered: Found. A call at 14:02, answered after 30 seconds.",
                      [text for name, text in self.model.asked if name == "next_step"][-1])
        self.assertIn("Answer: Found. A call at 14:02", manager.get(f"/complaints/{case['id']}").text)

    def test_a_person_takes_over_when_no_colleague_answers_in_two_working_days(self):
        case = self.ask("payments", {"step": "colleague", "request": "Please look for a letter to Daniel Oduya of 30 December."})
        self.start(today=cases_module.dates.add_working_days(self.cases.today, 3))
        self.cases.work()
        case = self.cases.get(case["id"])
        self.assertEqual((case["at_colleague"], case["agent"]["ending"], case["suggestion"]["outcome"]), (None, agent.NO_COLLEAGUE, PERSON))


class SentBack(DecidingTest):
    def test_the_agent_prepares_a_new_suggestion_and_the_first_one_stays(self):
        self.cases.switch_planning(True, "Test")
        self.ready("120")
        self.model.says["next_step"] = path("payments", {"step": "ready", "outcome": "Accept", "records": ["W011"]})
        self.approve("teamleader", "Send back", "Please look at the interest again")
        self.cases.work()
        case = self.case()
        self.assertEqual((case["status"], case["suggestion"]["outcome"]), (cases_module.SENT_BACK, ACCEPT))
        self.assertEqual(case["agent"]["earlier"][0]["sent_back"], "Please look at the interest again")
        self.assertIn("An approver sent your first suggestion back, with this reason: Please look at the interest again",
                      [text for name, text in self.model.asked if name == "next_step"][0])
        self.assertIsNotNone(case["decision"])   # what the handler wrote stays
        page = self.as_("handler1").get("/complaints/1").text
        self.assertIn("Earlier suggestion of the agent", page)
        self.assertIn("Its first suggestion was: Accept", self.steps())


class SmallPayments(AppTest):
    """The agent pays back a charge of 50 pounds or less that we took by mistake, when all 10 conditions are true."""
    WRONG_CHARGE = "You charged me 10 pounds for paper statements on 1 December 2026. That is wrong, please pay it back.\n\nLeonard Ashcombe\nFW2002"

    def setUp(self):
        super().setUp()
        self.model.says["kind"] = ("Charge", "You charged me 10 pounds", "{}")
        self.model.says["verdict"] = ({"answer": "mistake", "record": "C004", "rule": "none", "reason": "It is free for this client."}, "{}")
        self.cases.switch_planning(True, "Test")

    def charge(self, text=WRONG_CHARGE, key="one"):
        self.model.says["next_step"] = path("charges", {"step": "ready", "outcome": "Accept", "records": ["C004"]})
        self.email(text, "Leonard Ashcombe", "leonard.ashcombe@mail.example", subject="Wrong charge", key=key)
        return self.cases.complaints()[0]

    def test_the_switch_starts_off_and_a_person_decides(self):
        self.assertFalse(self.cases.pays_by_itself()[0])
        case = self.charge()
        self.assertEqual((case["status"], case["simple"]["pays"], len(case["simple"]["to_pay"])), (cases_module.NEW, True, 10))
        self.assertIn(cases_module.PAYS_IS_OFF, case["check_first"])
        self.assertFalse(any("final response" in name for name in self.sent()))
        self.assertIn("May the agent pay this by itself? Yes", self.sign_in("complaints").get(f"/complaints/{case['id']}").text)

    def test_the_agent_pays_and_the_team_leader_checks_the_first_payment(self):
        manager = self.sign_in("complaints")
        manager.post("/agent-pays", data={"switch": "on"})
        case = self.charge()
        self.assertEqual((case["status"], case["paid_number"], case["decision"]["lost"], case["decision"]["interest"], case["decision"]["upset"]),
                         (cases_module.PAID_BY_AGENT, 1, "10", "0.05", "0"))
        letter = case["decision"]["letter"]
        for words in ("this was our mistake, and we are sorry", "10.05", "made automatically", "Financial Ombudsman Service"):
            self.assertIn(words, letter)
        self.assertIn(f"{case['number']} final response 1", self.sent())
        record = "\n".join(r["result"] for r in self.cases.record(case["id"]))
        self.assertIn("10.05 pounds: Approved by the agent, for Payments to pay", record)
        self.assertTrue(self.cases.must_check_payment(case))
        self.assertEqual(manager.post(f"/paid-by-agent/{case['id']}", data={"right": "right"}).status_code, 403)
        leader = self.sign_in("teamleader")
        page = leader.get("/paid-by-agent").text
        self.assertIn("Check needed", page)
        self.assertIn("Please write what is wrong.", leader.post(f"/paid-by-agent/{case['id']}", data={"right": "wrong"}).text)
        leader.post(f"/paid-by-agent/{case['id']}", data={"right": "wrong", "reason": "The client asked for paper statements."})
        case = self.cases.get(case["id"])
        self.assertEqual((case["status"], self.cases.pays_by_itself()[0], self.cases.closes_by_itself()[0]), (cases_module.REOPENED, False, False))
        self.assertEqual(case["paid_before"], "10.05")

    def test_a_right_payment_stays_and_only_every_fifth_is_checked(self):
        self.cases.switch_paying(True, "Test")
        case = self.charge()
        self.sign_in("teamleader").post(f"/paid-by-agent/{case['id']}", data={"right": "right"})
        case = self.cases.get(case["id"])
        self.assertEqual((case["status"], bool(case["payment_check"]), self.cases.pays_by_itself()[0]), (cases_module.PAID_BY_AGENT, True, True))
        self.assertEqual([self.cases.must_check_payment({"paid_number": n, "payment_check": None}) for n in range(1, 8)],
                         [True, False, False, False, False, True, False])

    def test_a_person_decides_when_the_client_asks_for_more_or_one_condition_fails(self):
        self.cases.switch_paying(True, "Test")
        case = self.charge(self.WRONG_CHARGE.replace("please pay it back", "I want compensation for my trouble"))
        self.assertEqual((case["status"], case["simple"]["pays"]), (cases_module.NEW, False))
        self.assertIn("The client may ask for more", [why for _, true, why in case["simple"]["to_pay"] if not true][0])

    def test_the_model_must_agree_and_automatic_closing_must_be_on(self):
        self.cases.switch_paying(True, "Test")
        self.model.says["verdict"] = ({"answer": "no mistake", "record": "C004", "rule": "none", "reason": "He asked for it."}, "{}")
        case = self.charge()
        self.assertEqual((case["status"], case["simple"]["pays"]), (cases_module.NEW, False))
        self.model.says["verdict"] = ({"answer": "mistake", "record": "C004", "rule": "none", "reason": "Free."}, "{}")
        self.cases.switch(False, "Test")
        self.model.says["same_matter"] = (False, "{}")
        self.charge(key="two")
        second = self.cases.complaints()[-1] if self.cases.complaints()[-1]["id"] != case["id"] else self.cases.complaints()[0]
        self.assertEqual(second["status"], cases_module.NEW)

    def test_with_fixed_steps_the_agent_never_pays(self):
        self.cases.switch_paying(True, "Test")
        self.cases.switch_planning(False, "Test")
        self.model.says["records"] = (["C004"], "{}")
        case = self.charge()
        self.assertEqual((case["status"], case["simple"].get("to_pay")), (cases_module.NEW, []))


class FollowUp(Asking):
    """At the start of a day the agent reminds, sends the 2-week update, and notes a pattern."""

    def on_day(self, working_days):
        self.start(today=cases_module.dates.add_working_days(date(2027, 1, 4), working_days))
        self.cases.work()
        return self.cases.complaints()[0]

    def test_one_reminder_after_three_working_days_and_none_on_the_fourth(self):
        case = self.ask("payments", {"step": "ask", "question": "Q2"})
        self.on_day(2)
        self.assertFalse(any("reminder" in name for name in self.sent()))
        self.on_day(3)
        self.assertEqual([name for name in self.sent() if "reminder" in name], [f"{case['number']} reminder"])
        mail = cases_module.mailbox.read((self.cases.box.sent / f"{case['number']} reminder.eml").read_bytes())
        self.assertIn("We asked you a question about your complaint on 4 January 2027.", " ".join(mail["text"].split()))
        notes = len(self.cases.record(case["id"]))
        self.on_day(4)
        self.assertEqual(len(self.cases.record(case["id"])), notes)

    def test_the_two_week_update_goes_out_by_itself_but_not_with_extra_support(self):
        case = self.ask("payments", "person")   # a person has to decide, so the complaint stays open
        self.assertFalse(any("update" in name for name in self.sent()))
        self.on_day(10)
        sent = [name for name in self.sent() if "update" in name]
        self.assertEqual(len(sent), 1)
        mail = cases_module.mailbox.read((self.cases.box.sent / f"{sent[0]}.eml").read_bytes())
        self.assertIn(agent.UPDATE, " ".join(mail["text"].split()))
        self.assertFalse(self.cases.must_update(self.cases.get(case["id"])))
        self.on_day(11)
        self.assertEqual(len([name for name in self.sent() if "update" in name]), 1)

    def test_no_update_by_itself_when_the_client_needs_extra_support(self):
        self.model.says["support"] = (["Large print"], "{}")
        case = self.ask("payments", "person")
        case = self.on_day(10)
        self.assertFalse(any("update" in name for name in self.sent()))
        self.assertTrue(self.cases.must_update(case))   # the handler gets the reminder, as before

    def test_a_person_gets_a_waiting_case_when_little_time_is_left(self):
        self.ask("payments", {"step": "colleague", "request": "Please look for a letter to Daniel Oduya of 30 December."})
        with closing(self.cases._open()) as db, db:   # as if the complaint had arrived long ago
            db.execute("UPDATE complaints SET final_response_by = ?, at_colleague = ?", ["2027-01-15", "2027-01-04"])
        case = self.on_day(1)
        self.assertEqual((case["at_colleague"], case["agent"]["ending"]), (None, agent.LITTLE_TIME))

    def test_a_pattern_is_noted_once_with_numbers_and_no_client(self):
        people = (("Daniel Oduya", "daniel.oduya@mail.example", "FW1002"), ("Jessica Marlowe", "jessica.marlowe@mail.example", "FW1005"),
                  ("Harriet Colwell", "harriet.colwell@mail.example", "FW1001"))
        for n, (name, address, client) in enumerate(people):
            self.model.says["next_step"] = path("payments", "person")
            self.email(f"My ISA withdrawal was late.\n\n{name}\n{client}", name, address, subject="Late", key=f"mail{n}")
            self.assertEqual(len(self.cases.patterns()), int(n == 2))
        note = self.cases.patterns()[0]["note"]
        self.assertIn("3 complaints since 4 January 2027 are about the same thing (late payment or transfer): CMP-0001, CMP-0002, CMP-0003.", note)
        self.assertFalse(any(name.split()[-1] in note for name, _, _ in people))
        self.cases.work()
        self.assertEqual(sum("Pattern" in r["result"] for r in self.cases.entries()[0]), 1)
        self.assertIn("3 complaints since", self.sign_in("complaints").get("/closed-by-agent").text)


class LinkForTheCrm(Asking):
    """The CRM reads what happened through a read-only link."""

    def read(self, after=0, key="right"):
        browser = TestClient(main.create_app(self.cases, self.staff, [], None, self.tests, crm_key="right"))
        return browser.get(f"/link/updates?after={after}", headers={"Authorization": f"Bearer {key}"} if key else {})

    def test_a_complaint_from_received_to_closed_each_update_once_and_in_order(self):
        self.ask("payments", {"step": "ask", "question": "Q2"})
        self.reply("The 1,500 pounds I asked for on 30 December.", "reply", self.READY)
        self.cases.work()
        found = self.read().json()["updates"]
        texts = [u["update"] for u in found]
        self.assertEqual(texts[:4], [updates.RECEIVED, updates.ACKNOWLEDGED, updates.QUESTION, updates.REPLIED])
        self.assertEqual(texts[4:], [updates.DECIDING] if self.cases.complaints()[0]["status"] == cases_module.NEW else [updates.LETTER, updates.CLOSED])
        self.assertEqual([u["number"] for u in found], sorted({u["number"] for u in found}))
        self.assertEqual(self.read(found[2]["number"]).json()["updates"], found[3:])
        self.assertEqual(self.read(found[-1]["number"]).json()["updates"], [])

    def test_a_simple_case_ends_with_the_letter_and_closed(self):
        self.ask("payments", self.READY)
        self.assertEqual([u["update"] for u in self.read().json()["updates"]], [updates.RECEIVED, updates.ACKNOWLEDGED, updates.LETTER, updates.CLOSED])

    def test_nothing_without_the_key_and_nothing_when_no_key_was_given(self):
        self.ask("payments", self.READY)
        for key in ("", "wrong"):
            answer = self.read(key=key)
            self.assertEqual((answer.status_code, answer.json()), (401, {"error": "no key"}))
        self.assertEqual(self.browser().get("/link/updates", headers={"Authorization": "Bearer "}).status_code, 401)
        self.assertEqual(TestClient(self.app).post("/link/updates").status_code, 405)

    def test_an_update_has_only_five_fields_and_shows_no_danger_and_no_hold(self):
        self.model.says["danger"] = ("yes", "I cannot go on", "{}")
        self.model.says["support"] = (["Large print"], "{}")
        on_hold = next(row["Client ID"] for row in self.cases.suggestions.history.sheets["Withdrawals"] if "on hold" in (row["Status"] or "").lower())
        client = self.cases.clients.by_id[on_hold]
        self.email(f"I cannot go on. My payment is late. {on_hold}", client["Main contact"], client["Email address"])
        found = self.read().json()["updates"]
        self.assertEqual([u["update"] for u in found], [updates.RECEIVED, updates.ACKNOWLEDGED, updates.DECIDING])
        for update in found:
            self.assertEqual(list(update), ["number", "client", "complaint", "day", "update"])
            self.assertIn(update["update"], updates.TEXTS)

    def test_a_message_without_a_known_client_and_a_thank_you_give_no_update(self):
        self.email("My payment is late.", "Nobody Known", "nobody@else.example")
        self.assertEqual(self.read().json()["updates"], [])
        self.model.says["complaint"] = ("no", "", "{}")
        self.email("Thank you, all is fine. FW1002", "Daniel Oduya", "daniel.oduya@mail.example", key="two")
        self.assertEqual(self.read().json()["updates"], [])


if __name__ == "__main__":
    import unittest
    unittest.main()
