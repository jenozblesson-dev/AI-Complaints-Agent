"""The finished pages. The order of the parts, the evidence, the causes, and adding a complaint by hand."""
import re
import shutil
import subprocess
import unittest
from datetime import date

import docx
import openpyxl

from helpers import LATE, PROJECT, AppTest, DecidingTest
from test_tests_page import right_model

from app import causes, main
from app.dates import SOURCES

PARTS = ["summary", "attention", "timeline", "outcome", "words", "letter", "decision"]


class Complaint(DecidingTest):
    def test_the_seven_parts_in_order(self):
        """P3-PAG-02: for the Complaints Manager, the handler and an approver, before and after the decision."""
        def parts(name):
            return re.findall(r'<section id="(\w+)"', self.as_(name).get("/complaints/1").text)
        self.assertEqual(parts("complaints"), PARTS)
        self.ready("100")
        for name in ("complaints", "handler1", "teamleader"):
            self.assertEqual(parts(name), PARTS)
        self.approve("teamleader")
        self.assertEqual(parts("complaints"), PARTS)

    def test_each_link_to_evidence_opens_its_exact_line(self):
        """P3-PAG-03: a reason from document 15, and the record behind it. W012 is an ISA withdrawal that was late."""
        self.model.says["records"] = (["W012"], "{}")
        self.email("My ISA money was late. FW1005", key="isa")
        page = self.as_("complaints").get("/complaints/2").text
        links = set(re.findall(r'class="evidence" href="#([^"]+)"', page))
        articles = re.findall(r'<article id="([^"]+)"', page)
        self.assertEqual(sorted(links), sorted(articles))  # each once, and no link without its line
        reasons = page[page.index('id="outcome"'):page.index('id="words"')]
        key = next(k for k in re.findall(r'href="#(rule-15[^"]+)"', reasons))
        panel = page[page.index(f'<article id="{key}"'):].split("</article>")[0]
        for words in ("15 Service standards", "Version 4", "Pay an ISA withdrawal | 3 working days"):
            self.assertIn(words, panel)
        self.assertIn("line-W012", links)
        record = page[page.index('<article id="line-W012"'):].split("</article>")[0]
        for words in ("Withdrawal ID: W012", "Client ID: FW1005", "Date asked: 23 November 2026"):
            self.assertIn(words, record)

    def test_the_next_step_follows_the_complaint(self):
        def step():
            return re.search(r"Next step:</strong> ([^<]+)<", self.as_("complaints").get("/complaints/1").text)[1]
        self.assertEqual(step(), "Choose a handler.")
        self.post("complaints", "handler", handler="handler1")
        self.assertIn("decides on the outcome", step())
        self.decide("100")
        self.assertIn("is writing the letter", step())
        self.cases.work()
        self.assertIn("sends it for approval", step())
        self.post("handler1", "send")
        self.assertEqual(step(), "Dominic Ashby-Vale and Gwen Tarrant must approve it or send it back.")
        self.approve("headservice", "Send back", "The date is wrong")
        self.assertIn("reads why it was sent back", step())

    def test_the_letter_is_saved_with_the_decision_or_alone(self):
        self.ready("100")
        page = self.as_("handler1").get("/complaints/1").text
        self.assertIn('<textarea name="letter" form="decide"', page)
        self.assertEqual(page.count('id="decide"'), 1)
        self.assertNotIn('name="letter"', self.as_("teamleader").get("/complaints/1").text)


class Lists(AppTest):
    def test_alerts_first_then_the_nearest_deadline(self):
        """P3-PAG-01"""
        self.model.says["danger"] = lambda text: ("yes", "", "{}") if "danger" in text else ("no", "", "{}")
        self.email("One. FW1001", on=date(2027, 1, 4), key="a")
        self.email("Two. FW1002", on=date(2026, 12, 7), key="b")
        self.email("Three, in danger. FW1003", on=date(2026, 12, 21), key="c")
        page = self.sign_in("complaints").get("/").text
        self.assertLess(page.index("Urgent"), page.index("Next deadline"))
        self.assertEqual(re.findall(r'<tr><td><a href="/complaints/(\d)"', page), ["2", "3", "1"])

    def test_nothing_comes_from_the_internet(self):
        """P3-PAG-04, the part without a browser: each page names only our own files, and forbids the browser to load others."""
        self.email("Hello FW1001")
        pages = [("complaints", p) for p in ("/", "/complaints/1", "/approvals", "/closed-by-agent", "/causes", "/tests")]
        for name, place in [*pages, ("service", "/add"), ("service", "/chat"), ("service", "/mailbox"), ("dpo", "/")]:
            answer = self.sign_in(name).get(place)
            with self.subTest(place):
                self.assertEqual(answer.status_code, 200)
                self.assertIn("default-src 'none'", answer.headers["content-security-policy"])
                self.assertEqual(re.findall(r'(?:src|href|action)="(?:https?:)?//[^"]*"', answer.text), [])
                for file in re.findall(r'(?:src|href)="(/static/[^"]+)"', answer.text):
                    self.assertEqual(self.browser().get(file).status_code, 200)
                self.assertNotIn(" style=", answer.text)  # the browser would refuse it
        for file in main.pages.STATIC.iterdir():
            # The only file that a style may load is our own logo, and an SVG names its own kind of file with an address that nobody opens
            text = file.read_text(encoding="utf-8").replace("url(logo-green.svg)", "").replace('xmlns="http://www.w3.org/2000/svg"', "")
            self.assertNotRegex(text, r"https?://|@import|url\(")

    def test_the_shared_sign_in_page(self):
        """The same page in every Fernhaven tool: only the box, and no line that says who it is for."""
        self.sign_in("complaints")
        page = self.browser().get("/sign-in").text
        self.assertIn('href="/static/sign-in.css"', page)
        self.assertNotRegex(page.lower(), r"staff|client|<nav|<header")
        wrong = self.browser().post("/sign-in", data={"name": "complaints", "password": "wrong"}).text
        self.assertIn('<p class="wrong" role="alert">The sign-in name or password is not correct.</p>', wrong)

    def test_the_one_look_of_all_staff_tools(self):
        """The shared files, at most one green panel, and the page that is open stands in the menu with the parts of the complaint under it."""
        self.email("Hello FW1001")
        manager = self.sign_in("complaints")
        for place in ("/", "/complaints/1", "/approvals", "/closed-by-agent", "/causes", "/record", "/tests"):
            page = manager.get(place).text
            with self.subTest(place):
                for file in ("base.css", "staff.css", "staff.js", "logo-green.svg"):
                    self.assertIn(f'"/static/{file}"', page)
                self.assertLess(page.index("staff.css"), page.index("complaints.css"))
                self.assertLessEqual(page.count('class="green'), 1)
                self.assertEqual(page.count("aria-current=page"), 1)
        parts = manager.get("/complaints/1").text
        menu = parts[parts.index('<nav class="menu"'):].split("</nav>")[0]
        self.assertEqual(re.findall(r'href="#(\w+)"', menu), PARTS)

    def test_what_the_client_wants(self):
        self.model.says["wants"] = "Please <b>pay</b> me back"
        self.email("Please <b>pay</b> me back. FW1001")
        page = self.sign_in("complaints").get("/complaints/1").text
        self.assertIn('"Please &lt;b&gt;pay&lt;/b&gt; me back"', page)
        self.model.says["wants"] = ""
        self.email("Something else. FW1002", key="two")
        self.assertIn("The client did not say", self.sign_in("complaints").get("/complaints/2").text)


class ByHand(AppTest):
    GOOD = {"name": "Harriet Colwell", "client_id": "fw1001", "day": "2026-12-30", "how": "In person", "words": "The form was wrong."}

    def test_the_same_deadlines_as_an_email(self):
        """P3-INT-09"""
        service = self.sign_in("service")
        page = service.post("/add", data=self.GOOD).text
        self.cases.work()
        by_hand, email = self.cases.get(1), self.email("The form was wrong. FW1002", on=date(2026, 12, 30))
        dates = ("acknowledge_by", "short_letter_by", "update_by", "eight_weeks", "final_response_by")
        self.assertEqual([by_hand[d] for d in dates], [email[d] for d in dates])
        self.assertEqual((by_hand["client"], by_hand["is_complaint"], by_hand["added_by"]), ("FW1001", "yes", "Farah Linton"))
        self.assertIsNotNone(by_hand["acknowledged"])
        self.assertIn("CMP-0001", page)  # Farah sees its status
        self.assertIn("Written down by Farah Linton", self.sign_in("complaints").get("/complaints/1").text)

    def test_what_is_missing_or_wrong(self):
        service = self.sign_in("service")
        for part, value, why in (("name", " ", "client&#x27;s name"), ("words", "", "what the client said"), ("client_id", "1001", "FW and 4 digits"),
                                 ("day", "2027-01-05", "after today"), ("day", "", "choose the day"), ("how", "By pigeon", "how the client complained")):
            page = service.post("/add", data={**self.GOOD, part: value}).text
            with self.subTest(part):
                self.assertIn(why, page)
                self.assertIn("Harriet Colwell" if part != "name" else "The form was wrong.", page)  # what was typed is not lost
        self.assertEqual(self.cases.all(), [])

    def test_without_a_client_id_a_person_chooses(self):
        self.sign_in("service").post("/add", data={**self.GOOD, "name": "Nobody Known", "client_id": ""})
        self.cases.work()
        self.assertEqual(self.cases.get(1)["status"], "Client not matched")
        self.sign_in("complaints").post("/complaints/1/client", data={"client_id": "FW1001"})
        self.assertIsNotNone(self.cases.get(1)["acknowledged"])

    def test_only_customer_services(self):
        for name in ("complaints", "handler1", "teamleader", "headservice", "headcompliance", "dpo"):
            browser = self.sign_in(name)
            self.assertEqual((browser.get("/add").status_code, browser.post("/add", data=self.GOOD).status_code), (403, 403))


class Causes(AppTest):
    def test_the_numbers_match_the_list_behind_them(self):
        """P3-PAG-05: the practice emails, October to December."""
        right_model(self.model)
        for file in main.PRACTICE.glob("*.eml"):
            self.cases.box.put_in(file.stem, file.read_bytes())
        self.cases.work()
        manager = self.sign_in("complaints")
        page = manager.get("/causes", params={"start": "2026-10"}).text
        self.assertIn("October 2026 to December 2026", page)
        links = re.findall(r'<a href="(/causes\?[^"]+)#list">(\d+)</a>', page)
        self.assertGreater(len(links), 10)
        for address, number in links:
            behind = manager.get(address.replace("&amp;", "&")).text
            behind = behind[behind.index('id="list"'):]
            self.assertEqual((behind.count("<tr><td>"), f": {number}</h2>" in behind), (int(number), True), address)
        whole = sum(c["is_complaint"] == "yes" for c in self.cases.all())
        self.assertIn(f"All complaints in these months: {whole}", page)
        best = re.findall(r"<li>([^:]+): <a[^>]+>(\d+)</a></li>", page)
        self.assertGreaterEqual(len(best), 3)
        self.assertNotIn(causes.NO_MISTAKE, [name for name, _ in best])
        self.assertIn("No complaints arrived", manager.get("/causes", params={"start": "2026-01"}).text)
        self.assertNotIn("/complaints/", self.sign_in("headservice").get("/causes").text)  # the numbers, but not each case
        self.assertEqual(self.sign_in("handler1").get("/causes").status_code, 403)

    def test_every_mistake_has_a_cause(self):
        """No mistake that the fixed rules can write is without a name."""
        history, seen = self.cases.suggestions.history, 0
        for client in self.cases.clients.by_id:
            steps = history.timeline(client)
            for step in steps:
                if step.mistakes:
                    case = {"kind": LATE, "suggestion": {"records": [step.id], "outcome": ""}, "decision": None}
                    self.assertNotIn(causes.cause(case, steps), (causes.NO_MISTAKE, causes.NOT_YET, causes.NOT_CLEAR))
                    seen += 1
        self.assertGreaterEqual(seen, 15)

    def test_each_mistake_shows_its_own_rule(self):
        """A broken promise to call back does not show the rule about answering calls, and a missed update shows document 12."""
        suggestions, seen = self.cases.suggestions, set()
        for client in self.cases.clients.by_id:
            for step in suggestions.history.timeline(client):
                for mistake in step.mistakes:
                    rule = suggestions._reason(step, mistake)["rule"]
                    for words, right in (("call back promised", ""), ("too little was paid", ""), ("No update", "Document 12"),
                                         ("Paid late", "Document 15"), ("same-day payment was approved", "Document 11"),
                                         ("did not ask for this service", "Document 07")):
                        if words in mistake:
                            self.assertTrue(rule.startswith(right) if right else rule == "", (mistake, rule))
                            seen.add(words)
        self.assertEqual(len(seen), 6)

    def test_top(self):
        self.assertEqual(causes.top({"a": 1, "b": 3, "c": 2, "d": 2, causes.NO_MISTAKE: 9}), [("b", 3), ("c", 2), ("d", 2)])
        self.assertEqual(len(causes.top({"a": 1, "b": 1, "c": 1, "d": 1})), 4)  # the same number, so none is left out
        self.assertEqual(causes.month_after(date(2027, 1, 1), -3), date(2026, 10, 1))


class RuleLines(unittest.TestCase):
    def test_each_line_is_in_its_document(self):
        """The lines in rules.json are word for word in the document that they name."""
        checked = 0
        for name, rule in SOURCES.items():
            if "line" not in rule:
                continue
            file = next(iter([*main.LIBRARY.glob(f"{rule['document']}.*"), *PROJECT.glob(f"{rule['document']}.docx")]))
            if file.suffix == ".pdf":
                if not shutil.which("pdftotext"):
                    continue
                text = " ".join(subprocess.run(["pdftotext", str(file), "-"], capture_output=True, text=True).stdout.split())
            elif file.suffix == ".xlsx":
                book = openpyxl.load_workbook(file)
                text = "\n".join(" | ".join(str(c) for c in row if c is not None) for row in book[rule["section"]].iter_rows(values_only=True))
            else:
                document = docx.Document(file)
                text = "\n".join([p.text for p in document.paragraphs] + [" | ".join(c.text for c in r.cells) for t in document.tables for r in t.rows])
            with self.subTest(name):
                self.assertIn(rule["line"], text)
            checked += 1
        self.assertGreaterEqual(checked, 7)


if __name__ == "__main__":
    unittest.main()
