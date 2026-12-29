"""The clients, and which client a message is about.

Only the columns named here are read. Anything else about a client never enters this app.
"""
import re
import unicodedata

import openpyxl

CLIENT = ["Client ID", "Client name", "Client type", "Product", "Client since"]
PERSON = ["Client ID", "Role", "Full name", "Date of birth", "Address"]
CONTACT = ["Client ID", "Main contact", "Email address", "Phone number", "Prefers"]
TITLES = {"mr", "mrs", "ms", "miss", "mx", "dr", "sir", "dame", "lord", "lady"}
COMPANY_ENDINGS = {"ltd", "limited", "plc", "llp", "co", "ab", "sa"}
MONTHS = "january february march april may june july august september october november december".split()


def _read(file, sheet, columns):
    book = openpyxl.load_workbook(file, read_only=True, data_only=True)
    heading, *rows = book[sheet].iter_rows(values_only=True)
    book.close()
    places = [heading.index(column) for column in columns]
    return [dict(zip(columns, (row[place] for place in places))) for row in rows if row[0]]


def plain(text):
    """Small letters without accents, titles or punctuation, with one space between words."""
    text = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode().lower()
    return " ".join(word for word in re.findall(r"[a-z0-9]+", text.replace("'", "")) if word not in TITLES)


class Clients:
    def __init__(self, shared_records, extra_clients, contacts):
        """`extra_clients` and `contacts` are lists of files. A later file adds to the ones before it."""
        self.by_id = {}
        for file in (shared_records, *extra_clients):
            for row in _read(file, "Clients", CLIENT):
                self.by_id[row["Client ID"]] = {**row, "People": []}
            for row in _read(file, "People", PERSON):
                self.by_id[row["Client ID"]]["People"].append(row)
        for file in contacts:
            for row in _read(file, "Contacts", CONTACT):
                self.by_id[row["Client ID"]].update(row)

    def match(self, sender_name, sender_address, text):
        """Gives the client ID or None, and the reason in words.

        A client ID in the message is enough. Without one, a full name must be in the message together with a second
        detail that agrees with our record: the email address, phone number, postcode or a date of birth.
        """
        given = {found.upper() for found in re.findall(r"\bfw\d{4}\b", text, re.I)}
        if given:
            known = given & self.by_id.keys()
            if len(given) == 1 and known:
                return known.pop(), "The client ID is in the message."
            return None, ("The message has more than one client ID." if len(given) > 1
                          else "The client ID in the message is not on our records.")
        words = f" {plain(sender_name)} . {plain(text)} "
        named = [i for i, client in self.by_id.items() if self._is_named(client, words)]
        agreed = {i: detail for i in named if (detail := self._second_detail(self.by_id[i], sender_address, text))}
        if len(agreed) == 1:
            client_id, detail = agreed.popitem()
            return client_id, f"The full name and the {detail} agree with our record."
        if agreed:
            return None, "More than one client fits: " + ", ".join(sorted(agreed)) + "."
        if named:
            return None, "The name is on our records, but no second detail agrees."
        return None, "No client ID or full name on our records was found."

    def _is_named(self, client, words):
        for person in client["People"]:
            first, *_, last = plain(person["Full name"]).split()
            if re.search(rf" {first}( [a-z]+)? {last} ", words):  # one middle name or letter may stand between
                return True
        if client["Client type"] in ("Company", "Trust"):
            name = [word for word in plain(client["Client name"]).split() if word not in COMPANY_ENDINGS]
            return f" {' '.join(name)} " in words
        return False

    def _second_detail(self, client, sender_address, text):
        if self.address_is_ours(client["Client ID"], sender_address):
            return "email address"
        if re.sub(r"\D", "", client["Phone number"]) in re.sub(r"\D", "", text):
            return "phone number"
        squeezed = re.sub(r"\s", "", text).upper()
        for person in client["People"]:
            if person["Address"] and (code := re.search(r"[A-Z]{1,2}\d{1,2} \d[A-Z]{2}$", person["Address"])):
                if code.group().replace(" ", "") in squeezed:
                    return "postcode"
            if person["Date of birth"] and self._has_date(person["Date of birth"], text):
                return "date of birth"
        return None

    @staticmethod
    def _has_date(day, text):
        month = MONTHS[day.month - 1]
        return bool(re.search(rf"\b0?{day.day}(st|nd|rd|th)?\s+(of\s+)?({month}|{month[:3]})\w*,?\s+{day.year}\b"
                              rf"|\b0?{day.day}[/.-]0?{day.month}[/.-]{day.year}\b", text, re.I))

    def address_is_ours(self, client_id, address):
        return address.strip().lower() == self.by_id[client_id]["Email address"].lower()
