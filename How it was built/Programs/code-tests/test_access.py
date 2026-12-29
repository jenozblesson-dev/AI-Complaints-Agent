"""Sign-in, and who can open what, through the real pages."""
import re
import unittest

from easy_passwords import make_easy
from helpers import PROJECT, AppTest

from app import main
from app.main import NO_ACCESS, REFUSED

OUTSIDE = ["newjoiner", "newbusiness", "amlanalyst", "senioraml", "mlro", "analyst", "marketing", "admin"]
INSIDE = ["service", "handler1", "handler2", "teamleader", "complaints", "headservice", "headcompliance", "dpo"]


class Access(AppTest):
    def test_k17_who_sees_what_also_through_a_direct_link(self):
        self.email("My payment is late. FW1001", subject="Private words")
        for name in OUTSIDE + INSIDE:
            browser = self.sign_in(name)
            start, case = browser.get("/"), browser.get("/complaints/1")
            choose = browser.post("/complaints/1/client", data={"client_id": "FW1001"}, follow_redirects=False)
            practice = browser.post("/practice-emails", follow_redirects=False) if name != "complaints" else None
            with self.subTest(name):
                self.assertEqual(NO_ACCESS in start.text, name in OUTSIDE)
                self.assertEqual("Private words" in start.text, name in ("complaints", "headservice"))
                self.assertEqual("Private words" in case.text, name == "complaints")
                self.assertEqual(case.status_code, 200 if name == "complaints" else 403)
                self.assertEqual(choose.status_code, 200 if name == "complaints" else 403)
                self.assertEqual(practice is None or practice.status_code == 403, True)
        self.assertEqual(len(self.cases.all()), 1)

    def test_nothing_opens_without_signing_in(self):
        self.set_up()
        for address in ("/", "/complaints/1"):
            self.assertEqual(self.browser().get(address, follow_redirects=False).headers["location"], "/sign-in")

    def test_the_closed_account(self):
        self.set_up()
        self.assertIn(REFUSED, self.browser().post(
            "/sign-in", data={"name": "leaver", "password": self.passwords["leaver"]}).text)

    def test_five_wrong_passwords_lock_for_15_minutes(self):
        self.set_up()
        right = {"name": "complaints", "password": self.passwords["complaints"]}
        for _ in range(5):
            self.assertIn(REFUSED, self.browser().post("/sign-in", data={**right, "password": "wrong"}).text)
        self.assertIn(REFUSED, self.browser().post("/sign-in", data=right).text)
        self.now += 15 * 60 + 1
        self.assertIn("Today is", self.browser().post("/sign-in", data=right).text)

    def test_signed_out_after_30_minutes_and_by_the_button(self):
        browser = self.sign_in("complaints")
        self.now += 30 * 60
        self.assertIn("Today is", browser.get("/").text)
        self.now += 30 * 60 + 1
        self.assertIn("Sign in", browser.get("/").text)
        browser = self.sign_in("complaints")
        browser.post("/sign-out")
        self.assertNotIn("Today is", browser.get("/").text)

    def test_easy_passwords(self):
        """The owner's choice for the test accounts. A closed account still cannot sign in."""
        people = main.everything(self.folder)[2]
        for _ in range(2):  # without accounts, and with them
            self.assertEqual(len(make_easy(self.staff, people)), 17)
            self.assertEqual(self.staff.sign_in("complaints", "complaints")["name"], "complaints")
        self.assertIsNone(self.staff.sign_in("complaints", "service"))
        self.assertIsNone(self.staff.sign_in("leaver", "leaver"))

    def test_passwords_are_shown_once_and_never_saved(self):
        self.set_up()
        self.assertEqual(len(self.passwords), 17)
        self.assertNotIn("<code>", self.browser().post("/set-up").text)
        saved = (self.folder / "complaints.db").read_bytes()
        self.assertFalse(any(p.encode() in saved for p in self.passwords.values()))

    def test_no_aml_detail_or_staff_note_is_read(self):
        self.email("Nobody calls me back. FW1017", "Colin Strathdee", "colin.strathdee@mail.example")
        page = self.sign_in("complaints").get("/complaints/1").text
        self.assertIn("Colin Strathdee", page)
        everything = page + repr(self.cases.clients.by_id)
        for words in ("scoring rules", "Source of wealth", "Last rating", "Staff note", "Amount", "trading"):
            self.assertNotIn(words, everything)

    def test_text_from_a_client_cannot_change_the_page(self):
        self.email("<script>alert(1)</script> FW1001", "<b>Harriet</b>", subject="<img src=x>")
        browser = self.sign_in("complaints")
        for address in ("/", "/complaints/1"):
            self.assertIsNone(re.search(r"<script>|<img|<b>", browser.get(address).text))

    def test_the_practice_mailbox(self):
        browser = self.browser()
        self.assertIn("No real email is sent.", browser.get("/mailbox").text)
        new = {"name": "Harriet Colwell", "address": "harriet.colwell@mail.example", "subject": "Late", "text": "Too late"}
        self.assertIn("Your message was sent.", browser.post("/mailbox", data=new).text)
        self.cases.work()
        self.assertIn("CMP-0001", browser.get("/mailbox", params={"address": "harriet.colwell@mail.example"}).text)
        self.assertNotIn("CMP-0001", browser.get("/mailbox", params={"address": "other@mail.example"}).text)
        self.assertIn("cannot be used", browser.post("/mailbox", data={**new, "address": "no address"}).text)
        self.assertEqual(len(self.cases.all()), 1)

    def test_no_page_or_code_uses_an_outside_address(self):
        for file in (PROJECT / "app").glob("*.py"):
            # 127.0.0.1 is this laptop itself, where Gemma runs
            self.assertNotRegex(file.read_text(encoding="utf-8"), r"https?://(?!127\.0\.0\.1[:/])", file.name)


if __name__ == "__main__":
    unittest.main()
