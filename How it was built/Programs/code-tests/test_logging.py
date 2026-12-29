"""Each email is logged with the right client, deadlines and acknowledgement."""
import unittest
from datetime import date
from email.message import EmailMessage

import openpyxl
from helpers import PROJECT, AppTest

from app import dates
from app.cases import NEW, NOT_MATCHED, OTHER_ADDRESS, NotPossible


class PracticeEmails(AppTest):
    def test_all_20_have_the_client_and_dates_of_the_answer_file(self):
        self.sign_in("complaints").post("/practice-emails")
        self.cases.work()
        rows = openpyxl.load_workbook(PROJECT / "tests" / "practice-answers.xlsx", data_only=True)["Answers"].iter_rows(
            values_only=True)
        heading = next(rows)
        answers = {row[0]: dict(zip(heading, row)) for row in rows}
        found = {case["file"].removesuffix(".eml"): case for case in self.cases.all()}
        self.assertEqual(sorted(found), [f"E{n:02d}" for n in range(1, 21)])
        for name, case in found.items():
            answer = answers[name]
            with self.subTest(name):
                self.assertEqual(case["client"] or "A person must choose", answer["Client"])
                if answer["Complaint?"] == "Yes":
                    self.assertEqual(
                        [case[k] for k in ("acknowledge_by", "short_letter_by", "eight_weeks", "final_response_by")],
                        [answer[k].date() for k in ("Acknowledge by", "End of 3rd working day", "8 weeks",
                                                    "Last working day before or on it")])
        waiting = {name for name, case in found.items() if not case["acknowledged"]}
        self.assertEqual(waiting, {"E04", "E18"})  # another address, and no client
        self.assertEqual(len(self.sent()), 18)

    def test_adding_them_twice_changes_nothing(self):
        manager = self.sign_in("complaints")
        manager.post("/practice-emails")
        self.cases.work()
        before = self.cases.all()
        manager.post("/practice-emails")
        self.cases.work()
        self.assertEqual(self.cases.all(), before)


class Deadlines(AppTest):
    def test_k2_christmas(self):
        due = dates.deadlines(date(2026, 12, 24))
        self.assertEqual((due["acknowledge_by"], due["short_letter_by"], due["final_response_by"]),
                         (date(2026, 12, 30), date(2026, 12, 31), date(2027, 2, 18)))

    def test_a_deadline_on_a_closed_day_moves_to_the_working_day_before(self):
        self.assertEqual(dates.deadlines(date(2026, 12, 11))["update_by"], date(2026, 12, 24))
        self.assertEqual(dates.deadlines(date(2026, 11, 2))["final_response_by"], date(2026, 12, 24))

    def test_a_weekend_is_day_0(self):
        self.assertEqual(dates.deadlines(date(2027, 1, 3))["acknowledge_by"], date(2027, 1, 5))


class Matching(AppTest):
    def match(self, text, sender="Someone", address="someone@post.example"):
        return self.cases.clients.match(sender, address, text)[0]

    def test_k9_a_near_name_is_never_guessed(self):
        self.assertIsNone(self.match("My payment is late.\n\nV. Dresen", "V. Dresen"))

    def test_two_near_names_are_kept_apart(self):
        for client, name in (("FW1006", "Viktor Dressen"), ("FW1007", "Victor Dresen")):
            address = self.cases.clients.by_id[client]["Email address"]
            self.assertEqual(self.match("My payment is late.", name, address), client)

    def test_a_name_alone_is_not_enough(self):
        self.assertIsNone(self.match("This is Harriet Colwell. My payment is late."))

    def test_a_name_with_a_date_of_birth_postcode_or_phone_number(self):
        phone = self.cases.clients.by_id["FW1001"]["Phone number"]
        for detail in ("born 23 August 1971", "born 23/08/1971", "I live at FB3 2QA", f"ring {phone}"):
            self.assertEqual(self.match(f"This is Harriet Colwell, {detail}."), "FW1001", detail)
        self.assertIsNone(self.match("This is Harriet Colwell, born 24 August 1971."))

    def test_two_records_of_one_person_need_a_choice(self):
        address = self.cases.clients.by_id["FW1014"]["Email address"]
        self.assertIsNone(self.match("Please help.", "Grace Hollinshead", address))
        self.assertEqual(self.match("Please help. FW1015", "Grace Hollinshead", address), "FW1015")

    def test_client_ids(self):
        self.assertEqual(self.match("I am fw1001"), "FW1001")
        self.assertIsNone(self.match("I am FW9999"))
        self.assertIsNone(self.match("FW1001 or FW1002"))

    def test_a_title_a_middle_name_and_a_company_name(self):
        ids = self.cases.clients.by_id
        self.assertEqual(self.match("Hello", "Sir Alastair Penhallow", ids["FW1009"]["Email address"]), "FW1009")
        self.assertEqual(self.match("Hello", "Harriet Jane Colwell", ids["FW1001"]["Email address"]), "FW1001")
        self.assertEqual(self.match("From Quayside Marine Supplies", "Accounts", ids["FW1024"]["Email address"]), "FW1024")


class TakingIn(AppTest):
    def test_one_acknowledgement_to_the_address_on_record(self):
        case = self.email("My payment is late. FW1001")
        self.assertEqual((case["status"], case["acknowledged"]), (NEW, date(2027, 1, 4)))
        letters = self.cases.box.sent_to("harriet.colwell@mail.example")
        self.assertEqual(len(letters), 1)
        for words in ("Dear Harriet Colwell", "CMP-0001", "1 March 2027", "Made-up company and data."):
            self.assertIn(words, letters[0]["text"])
        self.assertNotIn("{", letters[0]["text"])

    def test_k22_another_address_gets_nothing(self):
        case = self.email("I am writing for FW1001.", "Stranger", "stranger@post.example")
        self.assertEqual((case["client"], case["acknowledged"], self.sent()), ("FW1001", None, []))
        self.assertIn(OTHER_ADDRESS, case["check_first"])
        manager = self.sign_in("complaints")
        self.assertIn("I have checked", manager.get("/complaints/1").text)
        after = manager.post("/complaints/1/sender-checked").text
        self.assertNotIn("Nothing was sent", after)
        self.assertEqual(len(self.cases.box.sent_to("harriet.colwell@mail.example")), 1)
        self.assertEqual(self.cases.box.sent_to("stranger@post.example"), [])
        manager.post("/complaints/1/sender-checked")
        self.assertEqual(len(self.sent()), 1)

    def test_a_person_chooses_the_client(self):
        case = self.email("My payment is late.", "V. Dresen", "victor.dresen@mail.example")
        self.assertEqual((case["status"], case["client"], self.sent()), (NOT_MATCHED, None, []))
        manager = self.sign_in("complaints")
        self.assertIn("We could not match this to one client. Please choose.", manager.get("/complaints/1").text)
        self.assertIn("FW9999 is not a client ID", manager.post("/complaints/1/client", data={"client_id": "fw9999"}).text)
        manager.post("/complaints/1/client", data={"client_id": "fw1007"})
        case = self.cases.get(1)
        self.assertEqual((case["status"], case["client"]), (NEW, "FW1007"))
        self.assertEqual(len(self.sent()), 1)
        with self.assertRaises(NotPossible):
            self.cases.choose_client(1, "FW1006", "Julian Okoro")

    def test_an_attachment_is_listed_and_not_read(self):
        mail = EmailMessage()
        mail["From"], mail["Subject"] = "Harriet Colwell <harriet.colwell@mail.example>", "Photo"
        mail["Date"] = "Mon, 04 Jan 2027 09:00:00 +0000"
        mail.set_content("Please see the photo. FW1001")
        mail.add_attachment(b"FW1002", maintype="image", subtype="jpeg", filename="letter.jpg")
        self.cases.box.put_in("photo", bytes(mail))
        self.cases.work()
        self.assertIn("1 attachment. The agent did not read it: letter.jpg", self.cases.get(1)["check_first"])

    def test_a_long_message_goes_to_a_person(self):
        self.assertEqual(self.email("FW1001 " + "a" * 9_993)["check_first"], "")
        self.assertIn("too long", self.email("FW1001 " + "a" * 9_994, key="two")["check_first"])

    def test_strange_files_are_logged_and_stop_nothing(self):
        self.cases.box.put_in("a", b"")
        self.cases.box.put_in("b", b"From: x\nDate: Mon, 04 Jan 1999 09:00:00\nContent-Type: text/html\n\n<p>FW1001<br>Hi</p>")
        self.cases.box.put_in("c", bytes(range(256)))
        self.email("My payment is late. FW1001", key="d")
        found = {case["file"]: case for case in self.cases.all()}
        self.assertEqual(sorted(found), ["a.eml", "b.eml", "c.eml", "d.eml"])
        self.assertEqual({name for name, case in found.items() if not case["check_first"]}, {"d.eml"})
        self.assertEqual(found["b.eml"]["client"], "FW1001")

    def test_after_a_stop_nothing_is_sent_twice(self):
        send = self.cases.box.send
        self.cases._note, note = (lambda db, c, step, *rest, **more: (_ for _ in ()).throw(OSError("The laptop was switched off"))
                                  if step.startswith("6") else note(db, c, step, *rest, **more)), self.cases._note
        with self.assertRaises(OSError):
            self.email("My payment is late. FW1001")
        self.assertEqual((len(self.sent()), self.cases.get(1)["acknowledged"]), (1, None))
        self.start()
        self.cases.work()
        self.assertEqual((len(self.sent()), self.cases.get(1)["acknowledged"]), (1, date(2027, 1, 4)))
        self.assertEqual(sum(r["step"].startswith("6") for r in self.cases.record(1)), 1)


if __name__ == "__main__":
    unittest.main()
