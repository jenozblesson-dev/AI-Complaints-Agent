"""The record: every step of every complaint, one after the other. Nothing here can be changed or deleted by the app.

Each entry gets a code, worked out from its own words and from the code of the entry before it. So when somebody changes,
adds or deletes an entry in the file itself, the codes no longer fit, and the Record page says where that starts.
This shows a change, but it cannot stop one. A person who knows this program could also work out every code again.
"""
import hashlib
import json
from datetime import datetime

from app.dates import RULES, SOURCES

# Everything that the code protects, in this order
FIELDS = ("id", "time", "complaint", "step", "done_by", "used", "documents", "result", "full_answer")
VERSIONS = {rule["document"]: rule["version"] for rule in SOURCES.values()}


def prepare(db):
    db.execute("BEGIN IMMEDIATE")  # all of it or nothing, also when the app is closed half way
    db.execute("""CREATE TABLE IF NOT EXISTS record (id INTEGER PRIMARY KEY, time TEXT, complaint INTEGER, step TEXT, done_by TEXT, result TEXT,
                  full_answer TEXT)""")
    # How many entries there are, and the last code. Without this, nobody would see that the last entries are gone
    db.execute("CREATE TABLE IF NOT EXISTS record_end (id INTEGER PRIMARY KEY CHECK (id = 1), entries INTEGER, code TEXT)")
    if "code" not in [row[1] for row in db.execute("PRAGMA table_info(record)")]:  # a new app, or an older one
        for column in ("used", "documents", "code"):
            db.execute(f"ALTER TABLE record ADD COLUMN {column} TEXT DEFAULT ''")
        code = ""
        for number, entry in enumerate(list(_entries(db)), 1):
            code = _code(code, {**entry, "id": number})
            db.execute("UPDATE record SET id = ?, code = ? WHERE id = ?", [number, code, entry["id"]])
        db.execute("INSERT OR REPLACE INTO record_end VALUES (1, (SELECT COUNT(*) FROM record), ?)", [code])
    for change in ("UPDATE", "DELETE"):
        db.execute(f"""CREATE TRIGGER IF NOT EXISTS record_no_{change.lower()} BEFORE {change} ON record
                       BEGIN SELECT RAISE(ABORT, 'An entry in the record cannot be changed or deleted'); END""")


def add(db, complaint, step, done_by, result, full_answer="", used=""):
    """`used` is what the step looked at. The entry is saved together with the step itself, or not at all."""
    db.execute("UPDATE record_end SET entries = entries + 1")  # first, so that nobody else can write until this entry is saved
    number, before = db.execute("SELECT entries, code FROM record_end").fetchone()
    entry = dict(zip(FIELDS, (number, datetime.now().isoformat(timespec="seconds"), complaint, step, done_by, used, _documents(step), result, full_answer)))
    code = _code(before, entry)
    db.execute(f"INSERT INTO record ({', '.join(FIELDS)}, code) VALUES ({', '.join('?' * len(FIELDS))}, ?)", [*entry.values(), code])
    db.execute("UPDATE record_end SET code = ?", [code])


def first_change(db):
    """The first entry that was changed outside the app: (its number, what is wrong with it). None when every code fits."""
    end, code, number = db.execute("SELECT entries, code FROM record_end").fetchone(), "", 0
    for entry in _entries(db):
        number += 1
        if entry["id"] != number:
            return number, "This entry is missing."
        code = _code(code, entry)
        if entry["code"] != code:
            return number, "This entry is not the same as when the app saved it."
    if not end or number < end[0]:
        return number + 1, "This entry is missing."
    if number > end[0] or code != end[1]:
        return max(number, 1), "This entry was not saved by the app."
    return None


def _entries(db):
    found = db.execute("SELECT * FROM record ORDER BY id")
    names = [column[0] for column in found.description]
    return (dict(zip(names, row)) for row in found)


def _code(before, entry):
    return hashlib.sha256(json.dumps([before, *(entry[field] for field in FIELDS)], ensure_ascii=False).encode()).hexdigest()


def _documents(step):
    """The company documents that belong to a step, with the version that the app used."""
    return "; ".join(f"{name}, version {VERSIONS[name]}" for name in RULES["documents_of_each_step"].get(step.partition(".")[0], []))
