"""The updates for the CRM, through a read-only link.

An update has five fields: its own number, the client number, the complaint number, the day, and one of seven fixed texts. It never holds the
client's words, the outcome, an amount, a danger alert, extra support, a payment on hold, or anything about money laundering.
"""
import hmac
import os

RECEIVED, ACKNOWLEDGED, QUESTION, REPLIED = "Complaint received", "Acknowledgement sent", "Question sent, waiting for the client", "Client replied"
DECIDING, LETTER, CLOSED = "Waiting for a decision", "Final letter sent", "Complaint closed"
TEXTS = (RECEIVED, ACKNOWLEDGED, QUESTION, REPLIED, DECIDING, LETTER, CLOSED)
KEY = "FERNHAVEN_COMPLAINTS_KEY_CRM"  # the name in the environment. The key itself is never in a file


def take_key():
    """Reads the key once and removes it from the environment, so that no program that this app starts can get it."""
    return os.environ.pop(KEY, "")


def right_key(own, header):
    kind, _, key = (header or "").partition(" ")
    return bool(own) and kind == "Bearer" and hmac.compare_digest(own.encode(), key.encode())


def prepare(db):
    # AUTOINCREMENT: a number is never used again, so "everything after number 41" misses nothing
    db.execute("CREATE TABLE IF NOT EXISTS updates (number INTEGER PRIMARY KEY AUTOINCREMENT, client TEXT, complaint INTEGER, day TEXT, text TEXT)")


def note(db, complaint, today, *texts):
    """Adds updates in the same change of the database as what happened. Nothing is told about a message without a known client, or about
    one that never counted as a complaint. The same text twice in a row for one complaint says nothing new, so it is left out."""
    row = db.execute("SELECT client, is_complaint, arrived FROM complaints WHERE id = ?", [complaint]).fetchone()
    before = [r["text"] for r in db.execute("SELECT text FROM updates WHERE complaint = ? ORDER BY number", [complaint])]
    if not row["client"] or (row["is_complaint"] != "yes" and not before):
        return

    def add(day, text):
        db.execute("INSERT INTO updates (client, complaint, day, text) VALUES (?, ?, ?, ?)", [row["client"], complaint, day, text])
        before.append(text)
    if not before:
        add(row["arrived"][:10], RECEIVED)
    for text in texts:
        if text != before[-1]:
            add(today.isoformat(), text)


def after(db, number):
    return [{"number": row["number"], "client": row["client"], "complaint": f"CMP-{row['complaint']:04d}", "day": row["day"], "update": row["text"]}
            for row in db.execute("SELECT * FROM updates WHERE number > ? ORDER BY number", [number])]
