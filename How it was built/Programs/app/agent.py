"""The agent that plans its own steps. A trial version.

The AI model only chooses: in each turn it updates a short plan and picks one step from the list of steps that are allowed at that moment.
This program does every step, checks every choice, and decides nothing about money. A step that is not on the list cannot happen.
Everything is kept as plain data, so that the work can be shown on the page, kept in the record, and go on after a restart.
"""
import re

from app.dates import deadlines, working_days_used
from app.history import SOURCES, source
from app.reader import _choice, _message, _object
from app.suggest import ACCEPT, OFFER, REJECT, Suggestions

GOAL = "Find out what happened, and get this complaint ready to decide."
MOST_STEPS, MOST_REFUSED = 10, 3
MOST_QUESTIONS, DAYS_FOR_A_REPLY, DAYS_NEEDED_TO_ASK = 2, 5, 10
MOST_REQUESTS, DAYS_FOR_A_COLLEAGUE, STEPS_AFTER_A_CHECK = 2, 2, 3
DAYS_UNTIL_A_REMINDER, SAME_FOR_A_PATTERN, DAYS_OF_A_PATTERN = 3, 3, 30
REMINDER = ("We asked you a question about your complaint on {day}. We can look into it faster with your answer. If you don't know, please "
            "reply 'I don't know'.")
UPDATE = "We are still looking into your complaint. We will write to you again within 2 weeks. You can reply to this email to ask for a person."
# The approved questions (section 4). The agent chooses one, and cannot change it or add to it
QUESTIONS = {
    "Q1": "On which day did this happen? If you are not sure, please give us the closest date you can.",
    "Q2": "Which payment or transfer do you mean? Please tell us the amount, and the day you asked for it.",
    "Q3": "Which charge do you mean? Please tell us the amount, and the day it was taken.",
    "Q4": "Did you call or write to us more than once about this? If so, please tell us the days and times.",
    "Q5": "What did our colleague tell you, and on which day?",
    "Q6": "Which of your products is this about?",
}
LOOKS = {"payments": ("Withdrawals", "Transfers"), "charges": ("Charges",), "contacts": ("Contacts",),
         "changes": ("Address changes", "Earlier complaints")}
# What the model reads for each step, and what staff read on the page
STEPS = {
    "payments": ("Look at this client's withdrawals and transfers, with the working days used and allowed", "Looked at payments and transfers"),
    "charges": ("Look at this client's charges, and if the client asked for the service", "Looked at charges"),
    "contacts": ("Look at this client's calls, emails and letters, with promised call backs and answering times", "Looked at calls and emails"),
    "changes": ("Look at this client's address changes and earlier complaints", "Looked at changes and earlier complaints"),
    "rule": ("Look up a company rule on one topic", "Looked up a company rule"),
    "money": ("Work out the money lost and the interest for the records looked at so far", "Worked out days and money"),
    "deadline": ("Check how many working days are left until our final response is due", "Checked the deadline"),
    "ask": ("Ask the client one question from the list of questions, only for a fact that the records and the message do not give", "Asked the client a question"),
    "colleague": ("Ask a colleague to look for one record that is missing. Write the request in one sentence", "Asked a colleague for one thing"),
    "ready": ("Finish: the complaint is ready to decide. Give the outcome and the records that show it", "Finished: ready to decide"),
    "person": ("Finish: a person is needed, because something is missing. Say what is missing", "Finished: a person is needed"),
}
TOPICS = {"time allowed for payments and transfers": r"withdrawal|transfer", "answering calls and messages": r"phone|call|message|letter|email",
          "fees and charges": None, "new bank details": None}
OUTCOMES = {"Accept": ACCEPT, "Reject": REJECT, "Offer without accepting": OFFER}
# The kind of records that belongs to each type of complaint. "Ready to decide" is not offered until it was opened
BELONGS = {"Late payment or transfer": "payments", "Charge": "charges", "Poor service": "contacts", "Wrong information": "contacts",
           "Personal data": "contacts"}
READY, PERSON, LIMIT, REFUSED, NO_ANSWER = "ready", "person", "limit", "refused", "no answer"
NO_REPLY, WANTS_PERSON, NO_COLLEAGUE, CHECK_FAILED, LITTLE_TIME, DANGER = "no reply", "wants a person", "no colleague", "check failed", "little time", "danger"
ENDINGS = {READY: "The agent finished: ready to decide", PERSON: "The agent finished: a person is needed",
           LIMIT: f"The agent reached its limit of {MOST_STEPS} steps, so a person takes over",
           REFUSED: f"The agent made {MOST_REFUSED} choices in a row that are not allowed, so a person takes over",
           NO_ANSWER: "The AI model gave no usable answer, so a person takes over",
           NO_REPLY: f"The client did not reply to the question in {DAYS_FOR_A_REPLY} working days, so a person takes over",
           WANTS_PERSON: "The client asked for a person, so the agent stopped",
           NO_COLLEAGUE: f"No colleague answered the request in {DAYS_FOR_A_COLLEAGUE} working days, so a person takes over",
           DANGER: "The client's reply may show danger, so the agent stopped at once and a person takes over",
           LITTLE_TIME: f"Fewer than {DAYS_NEEDED_TO_ASK} working days are left and the agent still waited for an answer, so a person takes over",
           CHECK_FAILED: "The agent checked its own work twice and found a problem both times, so a person takes over"}


def new_state():
    return {"goal": GOAL, "turns": [], "opened": [], "seen": [], "ending": "", "outcome": "", "records": [], "reason": "",
            "asked": [], "waiting": "", "replies": [],
            # Requests to a colleague: [{"text", "answer", "found"}], the checks of its own work: [{"ok", "text"}], the limit of steps,
            # and what came before: an approver's reason for sending it back, and the suggestions made before that
            "requests": [], "at_colleague": False, "checks": [], "limit": MOST_STEPS, "sent_back": "", "earlier": []}


def asks_for_a_person(reply):
    """The question tells the client to reply with the word "person"."""
    return bool(re.search(r"\b(a |one |real |)(person|human)\b", reply, re.IGNORECASE))


class Work:
    """One complaint: what the agent has found, and the steps that this program does for it."""

    def __init__(self, text, kind, arrived, steps, rules, today, state=None, no_question=""):
        """`steps` is the client's timeline, and `rules` the lines of the company documents. `state` is the work so far.
        `no_question` says why no automatic question may go to this client, or nothing."""
        self.text, self.kind, self.arrived, self.steps, self.rules, self.today = text, kind, arrived, steps, rules, today
        self.state = new_state() | (state or {})
        self.no_question = no_question

    # What the agent may choose now

    def allowed(self):
        opened, seen = self.state["opened"], self.state["seen"]
        return [step for step in STEPS if not (
            (step in LOOKS or step in ("money", "deadline")) and step in seen
            or step == "money" and not opened
            or step == "rule" and not self.topics()
            or step == READY and BELONGS.get(self.kind) not in (None, *opened)
            # A question only after the records were looked at, so that the agent asks for nothing that we have
            or step == "ask" and (self.no_question or not self.questions() or BELONGS.get(self.kind) not in (None, *opened)
                                  or self.days_left() < DAYS_NEEDED_TO_ASK)
            or step == "colleague" and (len(self.state["requests"]) >= MOST_REQUESTS or BELONGS.get(self.kind) not in (None, *opened)))]

    def questions(self):
        asked = self.state["asked"]
        return [] if len(asked) >= MOST_QUESTIONS else [number for number in QUESTIONS if number not in asked]

    def topics(self):
        return [topic for topic in TOPICS if f"rule: {topic}" not in self.state["seen"]]

    def known(self):
        """The records that the agent has looked at."""
        return [step.id for step in self.steps if any(step.sheet in LOOKS[kind] for kind in self.state["opened"])]

    def steps_taken(self):
        return sum(not turn["refused"] for turn in self.state["turns"])

    # Doing one step

    def _lines(self, sheets):
        # A record without a mistake also says what the fixed rules found, such as the working days used and allowed
        kept = lambda step: "" if step.mistakes or step.sheet in ("Contacts", "Earlier complaints") else f". {Suggestions._kept(step)}"
        return [f"{step.id}: {Suggestions._for_model(step)}{kept(step)}" for step in self.steps if step.sheet in sheets] \
            or ["There is no such record for this client."]

    def days_left(self):
        return working_days_used(self.today, deadlines(self.arrived)["final_response_by"])

    def _rule(self, topic):
        if topic == "new bank details":
            return [f"{source(name)}: {SOURCES[name]['line']}" for name in ("extra_days_new_bank_account", "same_day_payment_approved_before")]
        start, pattern = ("Document 07", None) if topic == "fees and charges" else ("Document 15", TOPICS[topic])
        return [f"{where}: {line}" for where, line in self.rules.values()
                if where.startswith(start) and (not pattern or re.search(pattern, line, re.IGNORECASE))] or ["No rule found on this topic."]

    def do(self, answer):
        """Does one chosen step. Gives (what it found, or why it was refused; refused?; finished?)."""
        step, state = answer.get("step"), self.state
        if step not in self.allowed():
            return "This step is not allowed now. Choose a step from the list.", True, False
        if step in LOOKS:
            state["opened"].append(step)
            state["seen"].append(step)
            return "\n".join(self._lines(LOOKS[step])), False, False
        if step == "rule":
            topic = answer.get("topic")
            if topic not in self.topics():
                return "Choose a topic from the list that you have not looked up yet.", True, False
            state["seen"].append(f"rule: {topic}")
            return "\n".join(self._rule(topic)), False, False
        if step == "money":
            state["seen"].append(step)
            lines = [f"{s.id}: {m.why}, {m.amount} pounds. Interest: {m.working}" for s in self.steps if s.id in self.known() for m in s.money]
            return "\n".join(lines or ["The fixed rules find no money lost and no interest in the records looked at so far."]), False, False
        if step == "deadline":
            state["seen"].append(step)
            return f"{self.days_left()} working days are left until the final response is due.", False, False
        if step == "ask":
            number = answer.get("question")
            if number not in self.questions():
                return "Choose a question from the list that you have not asked yet.", True, False
            state["asked"].append(number)
            state["waiting"] = number
            return f"Asked the client: {QUESTIONS[number]}", False, True
        if step == "colleague":
            request = " ".join(str(answer.get("request") or "").split())
            if len(request) < 15 or request.lower() == "none":
                return "Write the request to your colleague in one full sentence: which record, of which day.", True, False
            state["requests"].append({"text": request[:300], "answer": "", "found": None})
            state["at_colleague"] = True
            return f"Asked a colleague: {request[:300]}", False, True
        if step == READY:
            outcome, records = answer.get("outcome"), list(dict.fromkeys(answer.get("records") or []))
            if outcome not in OUTCOMES:
                return f"Not accepted yet. Give an outcome: {', '.join(OUTCOMES)}. You gave: {outcome}.", True, False
            if not records or not set(records) <= set(self.known()):
                return ("Not accepted yet. Name the IDs of the records that show it, from the records that you have looked at: "
                        f"{', '.join(self.known()) or 'none yet'}. You named: {', '.join(map(str, records)) or 'none'}."), True, False
            state.update(ending=READY, outcome=OUTCOMES[outcome], records=records, reason=answer.get("reason", ""))
            return f"Ready to decide: {outcome}, shown by {', '.join(records)}", False, True
        state.update(ending=PERSON, reason=answer.get("reason", ""))
        return "A person is needed: " + answer.get("reason", ""), False, True

    # Asking the model

    def question(self):
        """What the model is shown in one turn."""
        turns = self.state["turns"]
        found = "\n\n".join(f"Step {n}, {t['step']}{' (not allowed)' if t['refused'] else ''}: {t['result']}" for n, t in enumerate(turns, 1)) or "Nothing yet."
        plan = "\n".join(f"- {line}" for line in (turns[-1]["plan"] if turns else [])) or "No plan yet."
        can = self.allowed()
        topics = f'The topics for "rule": {", ".join(self.topics())}.\n' if "rule" in can else ""
        if "ask" in can:
            topics += 'The questions for "ask":\n' + "\n".join(f"{number}: {QUESTIONS[number]}" for number in self.questions()) + "\n"
        replies = f"\nAn approver sent your first suggestion back, with this reason: {self.state['sent_back']}\n" if self.state["sent_back"] else ""
        replies += "".join(f"\nYou asked a colleague: {r['text']}\nThe colleague answered: {'Found. ' + r['answer'] if r['found'] else 'Not found.'}\n"
                           for r in self.state["requests"] if r["found"] is not None)
        replies += "".join(f"\nYou checked your own work and found this problem: {c['text']}\n" for c in self.state["checks"] if not c["ok"])
        replies += "".join(f"\nYou asked the client: {QUESTIONS[r['question']]}\nThe client replied: {r['text']}\n" for r in self.state["replies"])
        return f"""{_message(self.text)}

You look into this complaint for Fernhaven Wealth. The type of the complaint is: {self.kind}.
Your goal: {GOAL}

Your plan so far:
{plan}

What you have found so far:
{found}
{replies}
Choose your next step. You have {self.state["limit"] - self.steps_taken()} steps left. A step that you did already is not on the list any more, \
because what it found is above. These are the steps that you can choose now:
{chr(10).join(f'"{name}": {STEPS[name][0]}' for name in can)}
{topics}
How to work:
- First look at the records that belong to what the client complains about.
- Choose "ready" when the records show what happened: "Accept" when we made a mistake, "Reject" when we did not. Choose "Offer \
without accepting" only when the records cannot show who is right. Name the IDs of the records that show it.
- Choose "ask" only when the client's message does not say which record or which day it is about, and the records cannot tell you. \
Most complaints need no question.
- Choose "colleague" only when the client names a call, a letter or a payment that is not in the records.
- Choose "person" when a needed fact is still missing after you looked.

Answer with: your plan (at most 4 short lines of what you still need to know), the step, a reason in one sentence, and where the \
step needs it: the topic, the question, the request to a colleague, the outcome, and the IDs of the records that show it. Use "none" or an empty list for what the step does not need."""

    def form(self):
        """The form of the answer. It holds only the steps, topics and records that are allowed now."""
        records = {"type": "array", "items": _choice(self.known()) if self.known() else {"type": "string"}}
        return _object(plan={"type": "array", "items": {"type": "string"}, "maxItems": 4}, step=_choice(self.allowed()),
                       reason={"type": "string"}, topic=_choice([*self.topics(), "none"]),
                       question=_choice([*(self.questions() if "ask" in self.allowed() else []), "none"]), request={"type": "string"}, outcome=_choice([*OUTCOMES, "none"]), records=records)

    def turn(self, model):
        """One turn: the model chooses, this program does it. Gives True when the work has ended."""
        state = self.state
        if state["ending"] or state["waiting"] or state["at_colleague"]:
            return True
        refused = 0
        for turn in reversed(state["turns"]):
            if not turn["refused"]:
                break
            refused += 1
        if self.steps_taken() >= state["limit"] or refused >= MOST_REFUSED:
            state.update(ending=LIMIT if self.steps_taken() >= state["limit"] else REFUSED)
            return True
        answer, full = model.next_step(self.form(), self.allowed(), self.question())
        result, was_refused, finished = self.do(answer)
        detail = answer.get("topic") if answer.get("step") == "rule" else answer.get("question") if answer.get("step") == "ask" else ""
        if state["ending"] == READY:
            result, finished = self._check_own_work(model, result)
        if answer.get("step") == READY:  # kept also when it was refused, so that a person can see what the agent named
            detail = f"{answer.get('outcome')}, records: {', '.join(map(str, answer.get('records') or [])) or 'none'}"
        state["turns"].append({"plan": [str(line) for line in answer.get("plan") or []][:4], "step": str(answer.get("step")),
                               "reason": str(answer.get("reason", "")), "detail": detail or "", "result": result, "refused": was_refused,
                               "full": full})
        return finished

    def _check_own_work(self, model, result):
        """Before "ready to decide" counts, the model is asked once more, with another instruction: does the reason fit the records that
        it names? After the first problem the agent goes on, with a few more steps. After the second, a person gets the case."""
        state = self.state
        shown = "\n".join(line for line in self._lines([s for sheets in LOOKS.values() for s in sheets]) if line.split(":")[0] in state["records"])
        answer, _ = model.check_work(f"""{_message(self.text)}

A colleague looked into this complaint for Fernhaven Wealth and wants to finish with this result.
Outcome: {next(name for name, value in OUTCOMES.items() if value == state["outcome"])}
Reason: {state["reason"]}
The records that are named as proof:
{shown}

Check this work. Does the reason fit what these records say, and does the outcome follow from them? "Accept" needs a mistake of \
ours in these records. "Reject" needs records that show no mistake of ours. Answer "yes" when it fits. Answer "no" only for a clear \
problem, and say in one sentence what the problem is.""")
        if answer["fits"] == "yes":
            state["checks"].append({"ok": True, "text": "The agent checked its own work and found no problem."})
            return f"{result}\nOwn check: no problem found.", True
        problem = str(answer.get("problem") or "No reason given.")[:300]
        state["checks"].append({"ok": False, "text": problem})
        if sum(not check["ok"] for check in state["checks"]) >= 2:
            state.update(ending=CHECK_FAILED, reason="First check: " + " Second check: ".join(c["text"] for c in state["checks"] if not c["ok"]))
            return f"{result}\nOwn check, second time: {problem} A person takes over.", True
        state.update(ending="", outcome="", records=[], limit=self.steps_taken() + 1 + STEPS_AFTER_A_CHECK)  # this step is not counted yet
        return f"{result}\nOwn check: {problem} The agent goes on, with at most {STEPS_AFTER_A_CHECK} more steps.", False

    def colleague_answered(self, found, text):
        request = self.state["requests"][-1]
        request.update(found=bool(found), answer=" ".join(text.split())[:500] if found else "")
        self.state["at_colleague"] = False

    def no_colleague(self):
        self.state.update(at_colleague=False, ending=NO_COLLEAGUE, reason=f"Not answered: {self.state['requests'][-1]['text']}")

    def reply(self, text, danger=False):
        """The client answered the question that the agent waits for. The agent goes on, unless the client asks for a person or may be
        in danger. The danger check has already run, and the team leader has the alert."""
        state = self.state
        state["replies"].append({"question": state["waiting"], "text": text})
        state["waiting"] = ""
        if danger:
            state.update(ending=DANGER, reason="The team leader has the alert.")
        elif asks_for_a_person(text):
            state.update(ending=WANTS_PERSON, reason="The client replied to the automatic question and asked for a person.")

    def little_time(self):
        self.state.update(waiting="", at_colleague=False, ending=LITTLE_TIME, reason="The agent waited for an answer.")

    def no_reply(self):
        self.state.update(waiting="", ending=NO_REPLY, reason=f"No reply to the question: {QUESTIONS[self.state['asked'][-1]]}")
