"""Makes a rehearsal for the final test: ten practice messages under other names, in the form of the final set. It is no score.

python code-tests/make_rehearsal.py        writes the folder tests/rehearsal
It shows that the test program works to the end, before the hidden set is used. The rehearsal never reads the hidden set.
"""
import json
import shutil
import sys
from pathlib import Path

import openpyxl

PROJECT = Path(__file__).resolve().parent.parent
MESSAGES = ["E03", "E05", "E07", "E09", "E14", "E17", "E20", "C01", "C02", "C07"]
NAMES = {old: f"R{number:02}" for number, old in enumerate(MESSAGES, 1)}
CLIENT = {"FW2003": "FW2199", "Morag Kinloch": "Tess Tern"}  # a client that the app does not know


def copy(source, target, change, only=()):
    """A copy with other words in it. `only` keeps the heading and the rows that have one of these in them."""
    book = openpyxl.load_workbook(source)
    for sheet in book:
        for row in sheet.iter_rows():
            for cell in row:
                cell.value = change.get(cell.value, cell.value)
        if only and sheet.title != "About":
            for number in range(sheet.max_row, 1, -1):
                if not set(only) & {cell.value for cell in sheet[number]}:
                    sheet.delete_rows(number)
    book.save(target)


def make(folder):
    data, tests, moved = PROJECT / "data", PROJECT / "tests", {"FW1005": "FW2199"}
    shutil.rmtree(folder, ignore_errors=True)
    (folder / "messages").mkdir(parents=True)
    for old, new in NAMES.items():
        if old.startswith("E"):
            words = (data / "practice-complaints" / f"{old}.eml").read_text(encoding="utf-8")
            (folder / "messages" / f"{new}.eml").write_text(words.replace("FW1005", "FW2199"), encoding="utf-8")
    copy(data / "practice-complaints" / "chats.xlsx", folder / "messages" / "chats.xlsx", NAMES | moved, set(NAMES.values()))
    copy(data / "extra-clients.xlsx", folder / "clients.xlsx", CLIENT, ("FW2199",))
    copy(data / "client-contacts.xlsx", folder / "contacts.xlsx", CLIENT, ("FW2199",))
    copy(data / "client-history.xlsx", folder / "history.xlsx", moved)
    copy(tests / "practice-answers.xlsx", folder / "answers.xlsx", NAMES | moved, set(NAMES.values()))
    records = json.loads((tests / "practice-records.json").read_text(encoding="utf-8"))["records"]
    (folder / "records.json").write_text(json.dumps({"records": {NAMES[old]: ids for old, ids in records.items() if old in NAMES}}), encoding="utf-8")


if __name__ == "__main__":
    sys.exit(make(PROJECT / "tests" / "rehearsal"))
