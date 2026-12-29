"""The practice mailbox: ordinary email files in two folders on this laptop. Nothing is sent over the internet."""
import html
import re
from datetime import datetime, timezone
from email import message_from_bytes, policy
from email.message import EmailMessage
from email.utils import format_datetime

US = "service@fernhaven.example"
OUR_NAME = "Fernhaven Wealth"


def read(raw):
    """The parts of one email that the app uses. An attachment is named, but never opened."""
    message = message_from_bytes(raw, policy=policy.default)
    sender = message["From"].addresses[0] if message["From"] and message["From"].addresses else None
    body = message.get_body(("plain", "html"))
    text = ""
    if body:
        try:
            text = body.get_content()
        except LookupError:  # an alphabet that Python does not know
            text = body.get_payload(decode=True).decode("utf-8", "replace")
        if body.get_content_type() == "text/html":
            text = re.sub(r"(?is)<(script|style).*?</\1>", " ", text)
            text = html.unescape(re.sub(r"<[^>]+>", " ", re.sub(r"(?i)<br\s*/?>|</p>", "\n", text)))
    return {"message_id": str(message["Message-ID"] or "").strip(),
            "sender_name": sender.display_name if sender else "",
            "sender_address": sender.addr_spec if sender else "",
            "subject": str(message["Subject"] or ""),
            "arrived": _in_utc(message["Date"].datetime) if message["Date"] else None,
            "text": text.replace("\r\n", "\n").strip(),
            "attachments": [part.get_filename() or "without a name" for part in message.iter_attachments()]}


def _in_utc(when):
    """One clock for every email. A date without a time zone is taken as UTC."""
    return when and (when.astimezone(timezone.utc) if when.tzinfo else when.replace(tzinfo=timezone.utc))


def write(sender_name, sender_address, to_name, to_address, subject, text, when, message_id, attachment=None):
    """An attachment is (file name, text)."""
    message = EmailMessage(policy=policy.SMTP)
    message["From"] = _named(sender_name, sender_address)
    message["To"] = _named(to_name, to_address)
    message["Subject"] = " ".join(subject.split())
    message["Date"] = format_datetime(when if when.tzinfo else when.replace(tzinfo=timezone.utc))
    message["Message-ID"] = f"<{message_id}>"
    message.set_content(text, cte="8bit")
    if attachment:
        message.add_attachment(attachment[1], filename=attachment[0], cte="8bit")
    return bytes(message)


def _named(name, address):
    from email.headerregistry import Address
    return Address(" ".join(name.split()), addr_spec=address)


class Mailbox:
    def __init__(self, folder):
        self.inbox, self.sent = folder / "inbox", folder / "sent"
        self.inbox.mkdir(parents=True, exist_ok=True)
        self.sent.mkdir(exist_ok=True)

    def arrived(self):
        return sorted(self.inbox.glob("*.eml"))

    def put_in(self, name, raw):
        """Saved under another name first, so that a half-written email is never read."""
        part = self.inbox / f"{name}.part"
        part.write_bytes(raw)
        part.replace(self.inbox / f"{name}.eml")

    def send(self, name, raw):
        """The same name replaces the same email, so nothing can be sent twice."""
        part = self.sent / f"{name}.part"
        part.write_bytes(raw)
        part.replace(self.sent / f"{name}.eml")

    def sent_to(self, address):
        """What a made-up client sees: only the emails sent to this address, the newest first."""
        found = []
        for file in self.sent.glob("*.eml"):
            message = message_from_bytes(file.read_bytes(), policy=policy.default)
            if message["To"].addresses[0].addr_spec.lower() == address.strip().lower():
                found.append({"subject": str(message["Subject"]), "date": message["Date"].datetime, "file": file.stem,
                              "text": message.get_body(("plain",)).get_content().replace("\r\n", "\n"),
                              "attachments": [(part.get_filename(), part.get_content().replace("\r\n", "\n")) for part in message.iter_attachments()]})
        return sorted(found, key=lambda m: (m["date"], m["file"]), reverse=True)


def now_on(day):
    """The time on the clock, on the day that the app treats as today."""
    return datetime.combine(day, datetime.now().time().replace(microsecond=0), timezone.utc)
