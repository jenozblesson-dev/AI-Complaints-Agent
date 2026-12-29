"""Small helpers shared by the code tests. Each test gets its own empty app in a temporary folder."""
import re
import sys
import tempfile
import unittest
from datetime import date, datetime, timezone
from pathlib import Path

PROJECT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT))

from fastapi.testclient import TestClient  # noqa: E402

from app import cases, mailbox, main, reader  # noqa: E402

LATE = "Late payment or transfer"


class PretendModel:
    """Takes the place of Gemma, so that these tests check only our own code. It answers what a test tells it to."""

    def __init__(self):
        self.stopped, self.asked = False, []
        self.says = {"danger": ("no", "", "{}"), "complaint": ("yes", "Hello", "{}"), "kind": ("Poor service", "Hello", "{}"),
                     "personal_data": ("no", "", "{}"), "support": ([], "{}"), "same_matter": (False, "{}"), "order": ("no", "", "{}"),
                     "chat_turn": ("answers", "{}"), "chat_details": ({}, "{}"), "wants": "",
                     "records": ([], "{}"), "verdict": None, "check_work": ({"fits": "yes", "problem": ""}, "{}"),
                     **dict.fromkeys(("second_problem", "legal", "for_another", "vulnerable"), (False, "{}")),
                     "letter": ("You told us that you are not happy with our service. We looked at our records.", "{}"), "band": ("Apology only, or under 100 pounds", "A short delay.", "{}")}

    def __getattr__(self, question):
        def answer(*texts):
            self.asked.append((question, texts[-1]))
            if self.stopped:
                raise reader.ModelStopped("connection refused")
            says = self.says[question]
            says = says(texts[-1]) if callable(says) else says
            if isinstance(says, Exception):
                raise says
            return says
        return answer


class AppTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(folder.cleanup)
        self.folder, self.now = Path(folder.name), 1_000_000.0
        self.model = PretendModel()
        self.start()

    def start(self, today=None):
        """Starts the app. Called again, it is the same app after it was closed, on another day if a test says so."""
        self.cases, self.staff, people, history, self.tests = main.everything(self.folder, model=self.model, **({"today": today} if today else {}))
        self.staff.clock = lambda: self.now
        self.app = main.create_app(self.cases, self.staff, people, history, self.tests, clock=lambda: self.now)

    def browser(self):
        return TestClient(self.app)

    def set_up(self):
        """Passwords exist only while a test runs."""
        page = self.browser().post("/set-up").text
        self.passwords = dict(re.findall(r"<td>(\w+)</td><td>[^<]*</td><td><code>([^<]+)</code></td>", page))

    def sign_in(self, name):
        if not self.staff.are_set_up():
            self.set_up()
        browser = self.browser()
        browser.post("/sign-in", data={"name": name, "password": self.passwords[name]})
        return browser

    def email(self, text, sender="Harriet Colwell", address="harriet.colwell@mail.example", subject="Hello",
              on=date(2027, 1, 4), key="one"):
        when = datetime(on.year, on.month, on.day, 9, tzinfo=timezone.utc)
        self.cases.box.put_in(key, mailbox.write(sender, address, "Fernhaven", mailbox.US, subject, text, when,
                                                 f"{key}@test.example"))
        self.cases.work()
        return self.cases.all()[-1]

    def sent(self):
        return sorted(f.stem for f in self.cases.box.sent.glob("*.eml"))


class DecidingTest(AppTest):
    """FW1011's withdrawal W011 was late, so the agent suggests to accept, with money and a band."""

    def setUp(self):
        super().setUp()
        self.model.says["kind"] = (LATE, "Hello", "{}")
        self.model.says["records"] = (["W011"], "{}")
        self.model.says["band"] = ("100 to 300 pounds", "It took effort.", "{}")
        history = self.cases.suggestions.history
        client = next(row["Client ID"] for row in history.sheets["Withdrawals"] if "W011" in row.values())
        self.client = self.cases.clients.by_id[client]
        self.email(f"My payment was late. {client}", self.client["Main contact"], self.client["Email address"])
        self.people = {}

    def as_(self, name):
        if name not in self.people:
            self.people[name] = self.sign_in(name)
        return self.people[name]

    def post(self, name, what, **data):
        return self.as_(name).post(f"/complaints/1/{what}", data=data)

    def case(self):
        return self.cases.get(1)

    def steps(self):
        return "\n".join(f"{r['done_by']}: {r['result']}" for r in self.cases.record(1))

    def decide(self, upset="100", name="handler1", **changes):
        found = self.case()["suggestion"]
        data = {"kind": LATE, "outcome": found["outcome"], "lost": found["lost"], "interest": found["interest"], "upset": upset, "letter": ""}
        return self.post(name, "decision", **data | changes)

    def ready(self, total, add="", **more):
        """A case of this total that waits for approval."""
        if not self.case()["handler"]:
            self.post("complaints", "handler", handler="handler1")
        self.decide(upset="0", lost=total, interest="0", lost_reason="Test", interest_reason="Test", upset_reason="Test", **more)
        self.cases.work()  # the agent drafts the letter
        if add:
            self.edit(add)
        self.post("handler1", "send")
        self.assertEqual(self.case()["status"], cases.WAITING)

    def edit(self, words):
        """The handler adds a sentence to the letter and keeps the rest of the decision."""
        now = self.case()["decision"]
        return self.post("handler1", "decision", **{k: now[k] for k in ("kind", "outcome", "lost", "interest", "upset")},
                         letter=now["letter"].replace("\n\nWhat we will do", f" {words}\n\nWhat we will do"))

    def approve(self, name, choice="Approve", reason="", version=None):
        return self.post(name, "approval", version=version or self.case()["version"], choice=choice, reason=reason)
