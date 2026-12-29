"""The frame of every page, in the one look of all Fernhaven staff tools: white header, menu on the left. Also the sign-in page and the panel with evidence.

base.css, staff.css, staff.js, sign-in.css, sign-in.js and logo-green.svg are the same files in every tool. Only complaints.css and complaints.js are ours."""
import re
from html import escape
from pathlib import Path

from app.dates import SOURCES
from app.history import source

STATIC = Path(__file__).parent / "static"
MADE_UP = "Made-up company and data. Personal project."
HEADLINE = "Every complaint, its deadline and its evidence in one place"
# The browser itself refuses anything from another address, so nothing can come from the internet
ONLY_OURS = "default-src 'none'; style-src 'self'; script-src 'self'; connect-src 'self'; img-src 'self'; form-action 'self'; frame-ancestors 'none'; base-uri 'none'"


F, FERN = "M92 212V96C92 66 112 48 146 48H204C204 78 184 96 152 96H122V212Z", "M134 158C134 132 150 116 176 116H190C190 142 174 158 148 158Z"


def logo(square, letter, fern):
    """The Fernhaven F, drawn in the page itself, so no picture has to be loaded."""
    return (f'<svg class="logo" viewBox="0 0 256 256" aria-hidden="true"><rect width="256" height="256" rx="58" fill="{square}"/><g transform="translate(-14 -2)">'
            f'<path d="{F}" fill="{letter}"/><path d="{FERN}" fill="{fern}"/></g></svg>')


def head(title, styles, scripts, more=""):
    return f"""<!doctype html>
<html lang="en-GB"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>{escape(title)}</title>{"".join(f'<link rel="stylesheet" href="/static/{name}">' for name in styles)}<link rel="icon" href="/static/logo-green.svg">
{"".join(f'<script src="/static/{name}" defer></script>' for name in scripts)}{more}</head>"""


def page(title, body, account=None, tabs=(), tab="", fresh="", parts="", about="Complaints"):
    """One full page. `fresh` is the address of a page that keeps itself up to date. `parts` is the list of what is on a long page, and stands under its line in the menu."""
    out = '<form method="post" action="/sign-out"><button class="quiet">Sign out</button></form>' if account else ""
    who = f'<div class="who">{escape(account["person"])}<span>{escape(account["job"])}</span></div>{out}' if account else ""
    me = f'<div class="me"><strong>{escape(account["person"])}</strong><br><span class="note">{escape(account["job"])}</span>{out}</div>' if account else ""
    links = "".join(f'<a href="{address}"{" aria-current=page" if address == tab else ""}>{escape(name)}</a>' + (parts if address == tab else "")
                    for address, name in tabs)
    again = f'<noscript><meta http-equiv="refresh" content="10;url={fresh}"></noscript>' if fresh else ""
    menu = f'<nav class="menu" id="pages" aria-label="Pages">{links}{me}</nav>' if links else ""
    button = '\n<button id="open" type="button" aria-expanded="false" aria-controls="pages">Menu</button>' if links else ""
    # complaints.js is first, so that it knows the page as it was sent, before staff.js prepares the lists for a phone
    return f"""{head(title, ("base.css", "staff.css", "complaints.css"), ("complaints.js", "staff.js"), again)}<body{f' data-fresh="{fresh}"' if fresh else ""}>
<a class="skip" href="#main">Go to the content</a>
<header><a class="brand" href="/"><span class="logo"></span><span><strong>Fernhaven Wealth</strong><span>{escape(about)}</span></span></a>{who}{button}</header>
<div class="desk{"" if menu else " alone"}">{menu}<main id="main" tabindex="-1">
<h1>{escape(title)}</h1>
{body}</main></div>
<footer>{MADE_UP}</footer></body></html>"""


def sign_in(message=""):
    """The sign-in page that all Fernhaven tools share: one line about the tool, and the box. It has a style file of its own."""
    wrong = f'<p class="wrong" role="alert">{escape(message)}</p>\n' if message else ""
    return f"""{head("Sign in - Complaints", ("sign-in.css",), ("sign-in.js",))}<body>
<div class="back" aria-hidden="true"><svg viewBox="80 40 132 180"><path class="stem" d="{F}"/><path class="fern" d="{FERN}"/></svg></div>
<div class="top">{logo("#1f5b3f", "#fff", "#8fd0ae")}<strong>Fernhaven Wealth</strong></div>
<main class="gate first"><div class="hello"><h2>{HEADLINE}</h2></div><form class="leaf" method="post" action="/sign-in">
<h1>Complaints</h1>
{wrong}<label>Sign-in name<input name="name" required autofocus autocomplete="username"></label>
<div class="pass"><label>Password<input id="password" name="password" type="password" required autocomplete="current-password"></label><button type="button" id="show" hidden>Show</button></div>
<button class="go">Sign in</button>
</form></main>
<footer class="foot"><p>{MADE_UP}</p></footer></body></html>"""


def table(heading, rows, label="", kind=""):
    """The cells in the rows are already safe HTML. A wide list gets a label, and then the keyboard can scroll it."""
    heads = "".join(f'<th scope="col">{escape(h)}</th>' for h in heading)
    body = "".join("<tr>" + "".join(f"<td>{cell}</td>" for cell in row) + "</tr>\n" for row in rows)
    kind = f' class="{kind or "list"}"' if kind or label else ""
    region = f' tabindex="0" role="region" aria-label="{escape(label)}"' if label else ""
    return f'<div class="wide"{region}><table{kind}><thead><tr>{heads}</tr></thead>\n<tbody>{body}</tbody></table></div>\n'


def steps_of(entries, open_all=False):
    """The cells of record entries. What a step used, the documents and the full answer are folded, but not on the page for a PDF."""
    rows = []
    for entry in entries:
        entry = {name: value if name == "complaint" else str(value or "") for name, value in entry.items()}  # an entry from outside the app can be empty
        more = "".join(f'<p class="note">{name}</p>\n<div class="words">{escape(entry[field])}</div>\n' for name, field in (
            ("What this step used", "used"), ("Company documents", "documents"), ("Full text or answer", "full_answer")) if entry[field])
        if more and not open_all:
            more = f"<details><summary>Details</summary>\n{more}</details>"
        complaint = escape(f"CMP-{entry['complaint']:0>4}") if entry["complaint"] else "All"
        rows.append([entry["id"], f'<span class="nowrap">{escape(entry["time"].replace("T", " "))}</span>', f'<span class="nowrap">{complaint}</span>',
                     escape(entry["step"]), escape(entry["done_by"]), escape(entry["result"]) + more])
    return rows


STEP_COLUMNS = ["Entry", "Saved at", "Complaint", "Step", "Done by", "Result"]


def message(text):
    return f'<p class="message" role="alert">{escape(text)}</p>\n' if text else ""


def facts(rows):
    """Names and values. The values are already safe HTML."""
    return '<dl class="facts">' + "".join(f"<dt>{escape(name)}</dt><dd>{value}</dd>\n" for name, value in rows) + "</dl>\n"


class Evidence:
    """Links to the exact lines behind a complaint. Each line that a link names is put in the panel, once."""

    def __init__(self, steps):
        self.steps, self.articles = {step.id: step for step in steps}, {}

    def _link(self, key, words, title, under, lines):
        self.articles.setdefault(key, f"""<article id="{key}" tabindex="-1" aria-label="{escape(title)}"><h2>{escape(title)}</h2>
<p class="note">{escape(under)}</p><div class="passage">{"".join(f"<p>{escape(line)}</p>" for line in lines)}</div>
<a class="button quiet close" href="#main">Close</a></article>
""")
        return f'<a class="evidence" href="#{key}">{escape(words)}</a>'

    def record(self, step_id):
        step = self.steps.get(step_id)
        if not step:
            return escape(step_id)
        # One field on each line. A semicolon inside a sentence does not start a new line
        return self._link(f"line-{step_id}", step_id, f"Record {step_id}", f"The client's history, sheet {step.sheet}",
                          re.split(r"; (?=[A-Z][^;:]{1,45}: )", step.line.replace("?: ", "? ")))

    def rule(self, rule):
        """`rule` is where it is, and for documents 15 and 07 also the line: "Document 15 ..., version 4, Standards | the line"."""
        where, _, line = rule.partition(" | ")
        if not line:  # only when one rule alone comes from this place
            lines = [rule.get("line") for name, rule in SOURCES.items() if source(name) == where]
            line = lines[0] if len(lines) == 1 else ""
        if not line:
            return escape(where)
        document, version, section = (where.removeprefix("Document ").split(", ", 2) + ["", ""])[:3]
        key = "rule-" + re.sub(r"\W+", "-", f"{document[:12]} {line[:40]}").strip("-").lower()
        return self._link(key, f"{document}, {version}", document, f"{version[:1].upper()}{version[1:]}, {section}", [line])

    def linked(self, text):
        """A text of ours, in which each record number and each rule becomes a link."""
        found = {}

        def keep(link):
            found[f"\x00{len(found)}\x00"] = link
            return list(found)[-1]

        for name, rule in SOURCES.items():
            if rule.get("line") and source(name) in text:
                text = text.replace(source(name), keep(self.rule(f"{source(name)} | {rule['line']}")))
        text = re.sub(r"\b[A-Z]\d{3}\b", lambda match: keep(self.record(match[0])) if match[0] in self.steps else match[0], text)
        text = escape(text)
        for mark, link in found.items():
            text = text.replace(mark, link)
        return text

    def panel(self):
        return f'<aside class="panel" aria-label="Evidence">{"".join(self.articles.values())}</aside>\n'
