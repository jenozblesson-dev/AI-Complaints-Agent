"""The chat page: a client makes a complaint, one question at a time.

Every sentence that the client reads is fixed wording. The AI model only reads what the client writes: is somebody in danger,
does it answer the question, and which other details are already in it. The chat never looks at the client records, so it
cannot tell anybody who is a client. Nothing is logged before the client confirms the summary.
"""
import json
import re
import secrets
import threading
from contextlib import closing
from datetime import datetime

from app import mailbox, reader
from app.cases import AGENT, RULE, NotPossible

CLIENT, WE = "Client", "Assistant"
# Where a chat is. Only LOGGED has become a complaint
OPEN, SUMMARY, PASSED, LOGGED = "Open", "Summary", "Passed to Customer Services", "Logged"
MOST_TRIES, LONGEST = 2, 2000

CALL_US = "call us Monday to Friday, 08:30 to 17:30"
HELLO = (f'Hello. I am an AI model, not a person. I can take your complaint and pass it to our team. If you want a person instead, press "Talk to a '
         f'person" or {CALL_US}.')
DANGER = "If anyone's life may be at risk, please call 999 straight away. I have told our team leader about your message."
WHEN_READY = "There is no hurry. When you are ready to go on with your complaint, this is the next question."
NO_RECORDS = "I cannot say who is or is not a client, and I cannot give any account details here."
ONLY_COMPLAINTS = f"I can only take complaints here. For anything else, please {CALL_US}."
NOT_UNDERSTOOD = "Sorry, I did not understand that."
TO_A_PERSON = f"I have passed this chat to our Customer Services team. To speak to them yourself, {CALL_US}."
NOT_AVAILABLE = f"The chat is not available right now. Please email us, or {CALL_US}."
THANKS = ("Thank you. We have your complaint. We will confirm it in writing within 2 working days, using the contact details on our record. "
          f"To change those details, please {CALL_US}.")
TOO_LONG = f"Please write less than {LONGEST:,} characters at a time."

# Each detail: its name in the summary, and the question. This is also the order of the questions
FIELDS = {
    "about": ("About", "What is your complaint about?"),
    "happened": ("What happened", "Please tell me what happened, with any amounts that you know."),
    "when": ("When", "When did it happen? Please give the dates that you know."),
    "product": ("Product", "Which product is it about? For example an ISA, a pension or an Investment Account."),
    "wants": ("What you want", "What would you like us to do?"),
    "name": ("Your name", "What is your full name? If you write for a company or for another person, please name them too."),
    "client_id": ("Client ID", "What is your client ID? It starts with FW. If you do not know it, just say so."),
    "detail": ("One more detail", "Without a client ID I need one more detail to find the right record. What is the phone number, the postcode or the "
                                  "email address that we have for you? If you would rather not say, that is fine too."),
}
CLIENT_ID = re.compile(r"\bFW ?(\d{4})\b", re.IGNORECASE)
EMAIL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
POSTCODE = re.compile(r"\b[A-Z]{1,2}\d{1,2}[A-Z]? ?\d[A-Z]{2}\b", re.IGNORECASE)
PERSON = re.compile(r"\b(talk|speak|chat) (to|with) (a |an |some)?(real |actual |human )?(person|human|someone|somebody|one|body|adviser|agent)\b"
                    r"|\b(want|need|get me) (a |an )?(real |actual )?(person|human)\b|^\W*(a )?(real )?(person|human)\W*$", re.IGNORECASE)
# What the model may find in a message besides the answer. A value also has to look like one, because a small model likes to fill every field
LOOKS_RIGHT = {
    "when": re.compile(r"\d|\b(today|yesterday|monday|tuesday|wednesday|thursday|friday|saturday|sunday|january|february|march|april|may|june|july"
                       r"|august|september|october|november|december|week|weeks|month|months|year|morning)\b", re.IGNORECASE),
    "product": re.compile(r"\b(isa|pension|investment account|savings)\b", re.IGNORECASE),
    "wants": re.compile(r"\b(want|would like|please|expect|refund|back|apolog\w+|sorry|explain|explanation|compensation)\b", re.IGNORECASE),
    "name": re.compile(r"^[^\W\d_][\w'’.-]*( [\w'’.,-]+)+$"),
}
A_FULL_STORY = 25  # words. A first message this long already says what happened


class Chats:
    def __init__(self, cases):
        self.cases, self.lock = cases, threading.Lock()
        with closing(cases._open()) as db, db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS chats (
                    id INTEGER PRIMARY KEY, secret TEXT UNIQUE, file TEXT, started TEXT, state TEXT, asking TEXT, tries INTEGER DEFAULT 0,
                    talk TEXT, details TEXT, danger TEXT DEFAULT '', danger_line TEXT DEFAULT '', danger_handled TEXT, complaint INTEGER,
                    done_by TEXT);""")

    # What is saved

    @staticmethod
    def _chat(row):
        return {**dict(row), "talk": json.loads(row["talk"]), "details": json.loads(row["details"]), "started": datetime.fromisoformat(row["started"])}

    def _find(self, column, value):
        with closing(self.cases._open()) as db:
            row = db.execute(f"SELECT * FROM chats WHERE {column} = ?", [value]).fetchone()
        return self._chat(row) if row else None

    def of(self, secret):
        """The chat of one browser. The secret in its cookie is the only way in, so a client sees only their own chat."""
        return self._find("secret", secret) if secret else None

    def of_complaint(self, case_id):
        return self._find("complaint", case_id)

    def all(self):
        with closing(self.cases._open()) as db:
            return [self._chat(row) for row in db.execute("SELECT * FROM chats ORDER BY id")]

    def for_a_person(self):
        """The chats that Customer Services must look at."""
        return [chat for chat in self.all() if chat["state"] == PASSED and not chat["done_by"]]

    def alerts(self):
        """Danger in a chat that is not a complaint yet. After that, the complaint carries the alert."""
        return [chat for chat in self.all() if chat["danger"] and not chat["danger_handled"] and chat["state"] != LOGGED]

    def _save(self, chat):
        with closing(self.cases._open()) as db, db:
            db.execute("UPDATE chats SET state = ?, asking = ?, tries = ?, talk = ?, details = ?, danger = ?, danger_line = ?, complaint = ? WHERE id = ?",
                       [chat["state"], chat["asking"], chat["tries"], json.dumps(chat["talk"]), json.dumps(chat["details"]), chat["danger"],
                        chat["danger_line"], chat["complaint"], chat["id"]])

    # The conversation

    def start(self, name=None, on=None):
        """A new chat. A test gives its own name and day."""
        secret = secrets.token_urlsafe(32)
        with self.lock, closing(self.cases._open()) as db, db:
            number = db.execute("SELECT COALESCE(MAX(id), 0) + 1 FROM chats").fetchone()[0]
            db.execute("INSERT INTO chats (secret, file, started, state, asking, talk, details) VALUES (?, ?, ?, ?, 'about', ?, '{}')", [
                secret, f"{name or f'chat-{number:04d}'}.chat", (on or mailbox.now_on(self.cases.today)).isoformat(), OPEN,
                json.dumps([[WE, f"{HELLO} {FIELDS['about'][1]}"]])])
        return secret

    def say(self, secret, text):
        """One message from the client, and the answer to it."""
        text = text.replace("\r\n", "\n").strip()
        with self.lock:
            chat = self.of(secret)
            if not chat or chat["state"] != OPEN:
                raise NotPossible("This chat is closed.")
            if not text:
                return
            if len(text) > LONGEST:
                raise NotPossible(TOO_LONG)
            chat["talk"].append([CLIENT, text])
            answer = []
            try:
                plain_danger = reader.danger_words(text)
                if plain_danger:  # found without the model, so it is saved before anything else can go wrong
                    self._danger(chat, "yes", plain_danger, answer)
                    self._save(chat)
                else:
                    self._look_for_danger(chat, text, answer)
                self._understand(chat, text, answer)
                self.cases.model_running = True
            except reader.ModelStopped:
                self.cases.model_running = False
                chat["state"] = PASSED  # what the client wrote is not lost
                answer.append(NOT_AVAILABLE)
            if answer and answer[0] == DANGER:  # it stands alone, so that nothing takes the attention away from it
                chat["talk"].append([WE, answer.pop(0)])
                if chat["state"] == OPEN:
                    answer.insert(0, WHEN_READY)
            chat["talk"].append([WE, " ".join(answer)])
            self._save(chat)

    def _look_for_danger(self, chat, text, answer):
        try:
            said, line, _ = self.cases.model.danger(text)
        except reader.NoUsableAnswer:
            said, line = "unclear", ""
        if said != "no":
            self._danger(chat, said, line, answer)

    @staticmethod
    def _danger(chat, said, line, answer):
        if chat["danger"] != "yes":
            chat["danger"], chat["danger_line"] = said, line
        chat["danger_handled"] = None
        answer.append(DANGER)

    def _understand(self, chat, text, answer):
        asking = chat["asking"]
        question = FIELDS[asking][1]
        if PERSON.search(text):
            return self._pass_on(chat, answer)
        try:
            does = self.cases.model.chat_turn(question, text)[0]
        except reader.NoUsableAnswer:
            does = "unclear"
        if does == "wants a person":
            return self._pass_on(chat, answer)
        if chat["danger"] and does in ("unclear", "asks something else"):  # somebody in danger is not asked the same question again
            does = "answers"
        if does != "answers":
            chat["tries"] += 1
            answer.append({"asks about a client or an account": NO_RECORDS, "asks something else": ONLY_COMPLAINTS}.get(does, NOT_UNDERSTOOD))
            if chat["tries"] >= MOST_TRIES:
                return self._pass_on(chat, answer)
            answer.append(question)
            return None

        chat["tries"] = 0
        details = chat["details"]
        self._keep(details, asking, text)
        self._other_details(details, text)
        chat["asking"] = self._next(details)
        if chat["asking"]:
            answer.append(FIELDS[chat["asking"]][1])
        else:
            chat["state"] = SUMMARY
            answer.append("Thank you. Please check the summary below. Nothing is sent before you confirm it.")
        return None

    @staticmethod
    def _keep(details, asking, text):
        """The answer to the question, in the client's own words. An empty value means that the client does not know it."""
        if asking == "client_id":
            found = CLIENT_ID.search(text)
            details["client_id"] = f"FW{found[1]}" if found else ""
        else:
            details[asking] = text
        if asking == "about" and len(text.split()) >= A_FULL_STORY:
            details["happened"] = ""  # it is already in the first message

    def _other_details(self, details, text):
        """Details that the client gave without a question. They are not asked again (P3-INT-04)."""
        if "client_id" not in details and (found := CLIENT_ID.search(text)):
            details["client_id"] = f"FW{found[1]}"
        if "detail" not in details and (found := EMAIL.search(text) or POSTCODE.search(text)):
            details["detail"] = found[0]
        missing = [field for field in LOOKS_RIGHT if field not in details]
        if missing and len(text.split()) > 3:
            try:
                found = self.cases.model.chat_details(text, missing)[0]
            except reader.NoUsableAnswer:
                return
            details.update({field: found[field].strip() for field in missing if found.get(field) and LOOKS_RIGHT[field].search(found[field].strip())})

    @staticmethod
    def _next(details):
        return next((field for field in FIELDS if field not in details and not (field == "detail" and details.get("client_id"))), None)

    @staticmethod
    def _pass_on(chat, answer):
        chat["state"] = PASSED
        answer.append(TO_A_PERSON)

    def want_a_person(self, secret):
        """The button "Talk to a person"."""
        with self.lock:
            chat = self.of(secret)
            if chat and chat["state"] in (OPEN, SUMMARY):
                chat["state"] = PASSED
                chat["talk"].append([WE, TO_A_PERSON])
                self._save(chat)

    # The summary

    @staticmethod
    def summary(chat):
        """[(field, its name, the client's words)] of everything that was given or asked."""
        return [(field, name, chat["details"][field] or ("In your first message" if field == "happened" else "Not known"))
                for field, (name, _) in FIELDS.items() if field in chat["details"]]

    def change(self, secret, field):
        """The client wants to correct one line, so that question comes again."""
        with self.lock:
            chat = self.of(secret)
            if not chat or chat["state"] != SUMMARY or field not in chat["details"]:
                raise NotPossible("Please choose what you want to change.")
            del chat["details"][field]
            chat["state"], chat["asking"], chat["tries"] = OPEN, field, 0
            chat["talk"].append([WE, FIELDS[field][1]])
            self._save(chat)

    def confirm(self, secret):
        """The client says that the summary is right. Only now it becomes a complaint."""
        with self.lock:
            chat = self.of(secret)
            if not chat or chat["state"] != SUMMARY:
                raise NotPossible("There is no summary to confirm.")
            self._log(chat, RULE, "The client confirmed the summary")

    def _log(self, chat, done_by, why):
        details = chat["details"]
        lines = [details.get("about") or next((text for who, text in chat["talk"] if who == CLIENT), ""), ""]
        for field, name in (("happened", "What happened"), ("when", "When"), ("wants", "Wants"), ("product", "Product")):
            if details.get(field):
                lines.append(f"{name}: {details[field]}")
        lines += ["", details.get("name", ""), details.get("client_id", "")]
        if not details.get("client_id") and details.get("detail"):
            lines[-1] = details["detail"]
        email = EMAIL.search(details.get("detail") or "")
        chat["complaint"] = self.cases.log_chat(chat["file"], {
            "message_id": "", "sender_name": details.get("name", ""), "sender_address": email[0] if email else "", "arrived": chat["started"],
            "attachments": [], "subject": "Chat", "text": "\n".join(lines).strip()}, done_by, why, chat)
        chat["state"] = LOGGED
        chat["talk"].append([WE, THANKS])
        self._save(chat)

    # What staff do

    def act_on_alert(self, chat_id, person):
        with self.lock, closing(self.cases._open()) as db, db:
            db.execute("UPDATE chats SET danger_handled = ? WHERE id = ?", [person, chat_id])
            self.cases._note(db, None, "2. Urgent signs", person, f"Has acted on the alert in chat {chat_id}")

    def done(self, chat_id, person):
        """Customer Services dealt with a chat that was passed on, and it is not a complaint."""
        with self.lock, closing(self.cases._open()) as db, db:
            if db.execute("UPDATE chats SET done_by = ? WHERE id = ? AND state = ? AND done_by IS NULL", [person, chat_id, PASSED]).rowcount:
                self.cases._note(db, None, "3. Is it a complaint?", person, f"Chat {chat_id} is dealt with, and is not a complaint")

    def log_for_client(self, chat_id, person):
        """Customer Services sees that a chat that was passed on is a complaint."""
        with self.lock:
            chat = self._find("id", chat_id)
            if not chat or chat["state"] != PASSED or chat["done_by"]:
                raise NotPossible("This chat is not waiting for a person.")
            if not any(who == CLIENT for who, _ in chat["talk"]):
                raise NotPossible("The client wrote nothing in this chat.")
            chat["details"].setdefault("about", "\n".join(text for who, text in chat["talk"] if who == CLIENT))
            self._log(chat, person, "Logged from a chat that was passed on")
