"""The web pages. pages.py holds the look, and the browser gets no text from here that is not made safe first."""
import logging
import os
import re
import secrets
import threading
import time
from contextlib import asynccontextmanager
from datetime import date
from decimal import Decimal
from html import escape
from pathlib import Path
from urllib.parse import quote, urlencode

from fastapi import Depends, FastAPI, Form, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles

from app import accounts, causes, checks, dates, decisions, mailbox, pages, testing
from app import agent as planning, updates
from app import chat as chat_module
from app.cases import AGENT_CLOSED, BY_AGENT, BY_HAND, CLOSED, DONE, PAID_BY_AGENT, PAID_TO_PAY, OTHER_ADDRESS, RULE, WAITING, Cases, NotPossible
from app.clients import Clients
from app.history import History, charge_list, pounds
from app.history import source as rule_source
from app.letters import Letters
from app.pages import STEP_COLUMNS, Evidence, facts, steps_of, table
from app.pages import message as shown_message
from app.reader import Reader
from app.suggest import Suggestions, rule_lines

# A second copy beside the first has its own port, and its own cookies, so that signing in to one does not sign out of the other
SIGNED_IN_COOKIE, CHAT_COOKIE = (name + os.environ.get("FERNHAVEN_COMPLAINTS_PORT", "") for name in ("complaints_signed_in", "complaints_chat"))
PROJECT = Path(__file__).resolve().parent.parent
LIBRARY = PROJECT.parent / "Shared" / "Library"
SHARED_STAFF = PROJECT.parent / "Shared" / "staff-accounts.xlsx"
SHARED_CLIENTS = PROJECT.parent / "Shared" / "client-records.xlsx"
PRACTICE = PROJECT / "data" / "practice-complaints"
TODAY = date(2027, 1, 4)
SIGNED_OUT_AFTER = 30 * 60  # seconds without activity

REFUSED = "The sign-in name or password is not correct."
SAVE_AS_PDF = '<p class="screen"><button type="button" class="quiet" data-print>Save as PDF</button></p>'
NO_ACCESS = "You do not have access to the complaints agent."
NOT_THIS_PAGE = "You do not have access to this page."

# Who may open the app, and what each person may do in this version
STAFF = {"service", "handler1", "handler2", "teamleader", "complaints", "headservice", "headcompliance", "dpo"}
SEES_ALL = {"complaints", "headservice"}
OPENS_CASES = {"complaints"}
SEES_ALERTS = {"teamleader", "complaints"}
ACTS_ON_ALERTS = {"teamleader"}
SEES_NOT_COMPLAINTS = {"service", "complaints"}
RUNS_TESTS = {"complaints"}
ENTRIES_ON_A_PAGE = 100
CHECKS_THE_AGENT = {"complaints"}
CHECKS_PAYMENTS = {"teamleader", "complaints"}  # the team leader checks the agent's payments, and the Complaints Manager can read the list
READS_THE_RECORD = {"complaints", "headcompliance"}
ADDS_COMPLAINTS = {"service"}
SEES_CAUSES = {"complaints", "headservice"}
HANDLERS, APPROVERS = set(decisions.HANDLERS), set(decisions.APPROVERS)

MODEL_STOPPED = "The AI model is not running. New complaints are logged and acknowledged, but not looked into yet."
CALL_999 = "If a person's life may be at risk, call 999 straight away. You do not need permission."
DATA_BREACH = """A data breach must reach you within 1 hour of finding it. If there is a risk to people, report it to the \
Information Commissioner's Office within 72 hours (document 18)."""


class SignInNeeded(Exception):
    pass


class NotAllowed(Exception):
    def __init__(self, account, message=NOT_THIS_PAGE):
        self.account, self.message = account, message


def create_app(cases, staff, staff_list, history, tests, practice=PRACTICE, clock=time.time, check_every=2, crm_key=""):
    names = {row[0]: row[1] for row in staff_list}
    choices, chats = decisions.Decisions(cases, names), chat_module.Chats(cases)
    signed_in = {}  # {secret in the browser's cookie: [sign-in name, time of the last activity]}
    stopping = threading.Event()

    def watch_the_mailbox():
        while not stopping.is_set():
            try:
                cases.work()
            except Exception:
                logging.exception("The new messages could not be handled. Trying again.")
            stopping.wait(check_every)

    @asynccontextmanager
    async def lifespan(app):
        watcher = threading.Thread(target=watch_the_mailbox, daemon=True)
        watcher.start()
        yield
        stopping.set()
        watcher.join(10)

    app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
    app.mount("/static", StaticFiles(directory=pages.STATIC))

    @app.middleware("http")
    async def only_our_own_files(request, call_next):
        answer = await call_next(request)
        answer.headers["Content-Security-Policy"] = pages.ONLY_OURS
        return answer

    def page(title, body, account=None, refresh=False, address="/", tab="/", parts="", about="Complaints"):
        """A page that keeps itself up to date shows new alerts, but does not keep a person signed in (see person)."""
        name = account["name"] if account else ""
        tabs = [(place, words) for place, words, who in (
            ("/", "Data complaints" if name == "dpo" else "Complaints", STAFF), ("/add", "Add a complaint", ADDS_COMPLAINTS),
            ("/approvals", "For approval", APPROVERS), ("/closed-by-agent", "Closed by the agent", CHECKS_THE_AGENT),
            ("/paid-by-agent", "Paid by the agent", CHECKS_PAYMENTS),
            ("/causes", "Causes", SEES_CAUSES), ("/record", "Record", READS_THE_RECORD), ("/tests", "Tests", RUNS_TESTS)) if name in who]
        return pages.page(title, body, account, tabs, tab, f"{address}?refresh=1" if refresh else "", parts, about)

    def person(request: Request):
        """The person behind the cookie. A closed account counts at once."""
        key = request.cookies.get(SIGNED_IN_COOKIE)
        name, last = signed_in.get(key, (None, 0))
        account = staff.get(name) if name and clock() - last <= SIGNED_OUT_AFTER else None
        if not account:
            signed_in.pop(key, None)
            raise SignInNeeded
        if "refresh" not in request.query_params:
            signed_in[key] = [name, clock()]
        if name not in STAFF:
            raise NotAllowed(account, NO_ACCESS)
        return account

    def allowed(names):
        def check(account=Depends(person)):
            if account["name"] not in names:
                raise NotAllowed(account)
            return account
        return check

    @app.exception_handler(SignInNeeded)
    def sign_in_needed(request, error):
        return RedirectResponse("/sign-in" if staff.are_set_up() else "/set-up", status_code=303)

    @app.exception_handler(NotAllowed)
    def not_allowed(request, error):
        return HTMLResponse(page("No access", f"<p>{escape(error.message)}</p>", error.account), status_code=403)

    # Signing in

    @app.get("/set-up", response_class=HTMLResponse)
    def set_up_page():
        if staff.are_set_up():
            return RedirectResponse("/sign-in", status_code=303)
        return page("Set up the accounts", """<div class="small"><p>This creates a password for each made-up person. The passwords are shown
once, on the next page. Have your password manager or a sheet of paper ready.</p>
<form method="post" action="/set-up"><button>Create the passwords</button></form></div>""")

    @app.post("/set-up", response_class=HTMLResponse)
    def set_up():
        try:
            passwords = staff.set_up(staff_list)
        except accounts.AlreadySetUp:
            return RedirectResponse("/sign-in", status_code=303)
        jobs = {row[0]: row[2] for row in staff_list}
        rows = [[escape(name), escape(jobs[name]), f"<code>{password}</code>"] for name, password in passwords.items()]
        return HTMLResponse(page("The passwords", """<p><strong>This page cannot be opened again.</strong> Copy the
passwords to a safe place now, not into a file in the project folder. The app keeps only a scrambled form of them.</p>
""" + table(["Sign-in name", "Job", "Password"], rows) + '<p><a href="/sign-in">Go to Sign in</a></p>'),
                            headers={"Cache-Control": "no-store"})

    @app.get("/sign-in", response_class=HTMLResponse)
    def sign_in_page():
        return pages.sign_in() if staff.are_set_up() else RedirectResponse("/set-up", status_code=303)

    @app.post("/sign-in", response_class=HTMLResponse)
    def sign_in(name: str = Form(""), password: str = Form("")):
        account = staff.sign_in(name.strip(), password)
        if not account:
            return pages.sign_in(REFUSED)
        key = secrets.token_urlsafe(32)
        signed_in[key] = [account["name"], clock()]
        answer = RedirectResponse("/", status_code=303)
        answer.set_cookie(SIGNED_IN_COOKIE, key, httponly=True, samesite="strict")
        return answer

    @app.post("/sign-out")
    def sign_out(request: Request):
        signed_in.pop(request.cookies.get(SIGNED_IN_COOKIE), None)
        return RedirectResponse("/sign-in", status_code=303)

    # The first page. Each person sees only the parts that their job needs

    @app.get("/", response_class=HTMLResponse)
    def first_page(account=Depends(person)):
        name, body = account["name"], ""
        if not cases.model_running:
            body += f'<p class="alert">{MODEL_STOPPED}</p>\n'
        if name in SEES_ALERTS:
            body += "".join(alert(case, name in ACTS_ON_ALERTS) for case in cases.alerts())
            body += "".join(chat_alert(chat, name in ACTS_ON_ALERTS) for chat in chats.alerts())
        if name in OPENS_CASES:
            body += "".join(f'<p class="check">{link(case)}: {escape(why)}</p>\n' for case, why in choices.problems())
        if name in CHECKS_THE_AGENT:
            body += "".join(f'<p class="check">{link(case)}: {second_check(case)}</p>\n' for case in cases.closed_by_agent() if cases.must_check(case))
            body += deadline_warnings()
        if name in HANDLERS | OPENS_CASES:
            body += updates_due(name)
        if name in APPROVERS:
            waiting = len(choices.waiting(name)) + len(choices.delays(name))
            body += (f'<section class="green"><p class="over">Needs you</p><p class="main">{waiting} complaint{" waits" if waiting == 1 else "s wait"} for your approval</p>'
                     '<div class="acts"><a class="button" href="/approvals">Open the list</a></div></section>\n'
                     if waiting else "<p>No complaint waits for your approval.</p>\n")
        if name in SEES_ALL | HANDLERS:
            body += complaints_list(name)
        if name in SEES_NOT_COMPLAINTS:
            body += added_by(account["person"]) if name in ADDS_COMPLAINTS else ""
            body += chats_for_a_person()
            body += not_complaints()
        if name == "dpo":
            body += data_complaints()
        if name in ACTS_ON_ALERTS and not cases.alerts() and not chats.alerts():
            body += "<p>There are no urgent messages.</p>"
        return page("Data complaints" if name == "dpo" else "Complaints", body or "<p>There is nothing for you here yet.</p>", account, refresh=True)

    def updates_due(name):
        """One line for each client who must hear from us. More than three are folded, so that the list of complaints stays in sight."""
        lines = [f'<p class="check">{link(case)}: {time_to_update(case)}</p>\n' for case in cases.complaints()
                 if cases.must_update(case) and name == (case["handler"] or "complaints")]
        return "".join(lines) if len(lines) <= 3 else (f'<details class="check"><summary>{len(lines)} clients are waiting for an update</summary>\n{"".join(lines)}</details>\n')

    def deadline_warnings():
        """For the Complaints Manager: the 8-week deadlines that are close, and the clients who wrote again after their last letter."""
        body = ""
        for case in sorted(cases.complaints(), key=lambda c: (c["answer_by"] or date.max, c["id"])):
            if warning := cases.warning(case):
                soon = cases.days_left(case) <= min(dates.RULES["deadline_warning_days"])
                body += f'<p class="{"alert" if soon else "check"}">{link(case)}: {warning}</p>\n'
            if case["status"] == CLOSED and any(not m["seen"] for m in case["more"]):
                body += f'<p class="check">{link(case)}: The client wrote again after our last letter. Read it, and open the complaint again if needed.</p>\n'
        return body

    def time_to_update(case):
        last = case["client_told"] or case["arrived"].date()
        since = "Our last update was" if case["client_told"] else "The complaint arrived"
        return f"Please update the client. {since} {(cases.today - last).days} days ago, on {dates.in_words(last)}."

    def client_name(case):
        client = cases.clients.by_id.get(case["client"])
        return escape(f"{client['Client name']} ({case['client']})") if client else "Not matched"

    def own_words(case):
        if case["file"].endswith(".chat"):
            chat = chats.of_complaint(case["id"])
            whole = f"<details><summary>Read the whole chat</summary>\n{conversation(chat)}</details>\n" if chat else ""
            return (f"<p>From {escape(case['sender_name']) or 'somebody without a name'}, in the chat, on {dates.in_words(case['arrived'].date())}</p>\n"
                    f'<div class="words">{escape(case["text"])}</div>\n{whole}')
        if case["file"].endswith(".hand"):
            return (f"<p>From {escape(case['sender_name'])}, {escape(case['subject'].lower())}, on {dates.in_words(case['arrived'].date())}. "
                    f"Written down by {escape(case['added_by'])}</p>\n<div class=\"words\">{escape(case['text'])}</div>\n")
        return (f"<p>From {escape(case['sender_name'])}, {escape(case['sender_address'])}, "
                f"on {dates.in_words(case['arrived'].date())}<br>Subject: {escape(case['subject'])}</p>\n"
                f'<div class="words">{escape(case["text"])}</div>\n')

    def alert(case, may_act):
        client = cases.clients.by_id.get(case["client"])
        phone = f", phone number on our record: {escape(client['Phone number'])}" if client else ""
        urgent = case["danger"] == "yes"
        title = "Urgent: someone may be in danger" if urgent else "Please check soon: the agent is not sure that everyone is safe"
        why = f'"{escape(case["danger_line"])}"' if case["danger_line"] else "The agent could not find or read the exact words."
        button = (f'<form method="post" action="/alerts/{case["id"]}"><button>I have acted on this</button></form>\n'
                  if may_act else "")
        return f"""<div class="{"alert" if urgent else "check"}"><p><strong>{title}. {case["number"]}</strong></p>
<p>{why}</p>\n<p>{CALL_999}</p>\n<p>{client_name(case)}{phone}</p>
<details><summary>Read the full message</summary>{own_words(case)}</details>\n{button}</div>\n"""

    def conversation(chat, client="Client"):
        return '<div class="talk">' + "".join(f'<p class="{who.lower()}"><strong>{client if who == chat_module.CLIENT else who}:</strong> <span class="said">{escape(text)}</span></p>\n' for who, text in chat["talk"]) + "</div>\n"

    def chat_alert(chat, may_act):
        """Danger in a chat, before it is a complaint. The client may still be typing."""
        urgent, details = chat["danger"] == "yes", chat["details"]
        title = "Urgent: someone may be in danger" if urgent else "Please check soon: the agent is not sure that everyone is safe"
        why = f'"{escape(chat["danger_line"])}"' if chat["danger_line"] else "The agent could not find or read the exact words."
        client = cases.clients.by_id.get(details.get("client_id"))
        known = (f"{escape(client['Client name'])} ({details['client_id']}), phone number on our record: {escape(client['Phone number'])}" if client
                 else escape(details.get("name") or "The client has not given a name or a client ID yet"))
        button = (f'<form method="post" action="/chats/{chat["id"]}/alert"><button>I have acted on this</button></form>\n' if may_act else "")
        return f"""<div class="{"alert" if urgent else "check"}"><p><strong>{title}. Chat {chat["id"]}</strong></p>
<p>{why}</p>\n<p>{CALL_999}</p>\n<p>{known}</p>
<details><summary>Read the whole chat</summary>{conversation(chat)}</details>\n{button}</div>\n"""

    @app.post("/chats/{chat_id}/alert")
    def act_on_chat_alert(chat_id: int, account=Depends(allowed(ACTS_ON_ALERTS))):
        chats.act_on_alert(chat_id, account["person"])
        return RedirectResponse("/", status_code=303)

    def chats_for_a_person():
        """Each chat that was passed on, because the client asked for a person or the chat did not understand."""
        waiting = chats.for_a_person()
        body = f"<h2>Chats that wait for a person</h2>\n<p>{len(waiting) or 'No'} chat{'' if len(waiting) == 1 else 's'}.</p>\n"
        for chat in waiting:
            body += f"""<div class="check"><p><strong>Chat {chat["id"]}</strong>, {dates.in_words(chat["started"].date())}</p>
{conversation(chat)}<form method="post" action="/chats/{chat["id"]}/passed"><button name="choice" value="complaint">This is a complaint</button>
<button class="quiet" name="choice" value="done">Not a complaint, and dealt with</button></form></div>
"""
        return body

    @app.post("/chats/{chat_id}/passed", response_class=HTMLResponse)
    def passed_chat(chat_id: int, choice: str = Form(""), account=Depends(allowed(SEES_NOT_COMPLAINTS))):
        try:
            if choice == "complaint":
                chats.log_for_client(chat_id, account["person"])
            elif choice == "done":
                chats.done(chat_id, account["person"])
        except NotPossible as error:
            return page("Complaints", f"<p><strong>{escape(str(error))}</strong></p>", account)
        return RedirectResponse("/", status_code=303)

    # The chat page, for clients. There is no sign-in, and the cookie opens only the client's own chat

    def chat_page(secret, message=""):
        chat = chats.of(secret)
        start = '<form method="post" action="/chat/start"><button>Start {} chat</button></form>\n'
        body = f'<p class="check" role="alert">{escape(message)}</p>\n' if message else ""
        if not chat:
            if not cases.model_running:
                return page("Chat", f"<p>{chat_module.NOT_AVAILABLE}</p>\n{start.format('a')}", about="Chat with us")
            return page("Chat", f"{body}<p>{chat_module.HELLO}</p>\n{start.format('a')}", about="Chat with us")
        person_button = '<form method="post" action="/chat/person"><button class="quiet">Talk to a person</button></form>\n'
        body = f'<div aria-live="polite">{conversation(chat, "You")}</div>\n{body}'
        if chat["state"] == chat_module.OPEN:
            body += f"""<form method="post" action="/chat"><p><label>Your message<br>
<textarea name="text" rows="4" maxlength="{chat_module.LONGEST}" required autofocus></textarea></label></p><button>Send</button>
<span class="busy" role="status"></span></form>
{person_button}"""
        elif chat["state"] == chat_module.SUMMARY:
            lines = chats.summary(chat)
            body += "<h2>Your complaint</h2>\n" + table(["", "What you told me"], [[escape(name), f'<span class="said">{escape(words)}</span>']
                                                                                for _, name, words in lines])
            body += ("""<form method="post" action="/chat/confirm"><button>Yes, this is right. Send my complaint</button></form>
<form method="post" action="/chat/change"><label>Something is wrong: <select name="field">""" + "".join(
                f'<option value="{field}">{escape(name)}</option>' for field, name, _ in lines) + f"""</select></label> <button class="quiet">Change this</button></form>
{person_button}""")
        else:
            body += start.format("a new")
        return page("Chat", f'<div class="chat">{body}</div>\n', about="Chat with us")

    def in_chat(request, action):
        """Does what the client asked, and shows the chat again. When it is not possible, the page says why."""
        secret = request.cookies.get(CHAT_COOKIE)
        try:
            action(secret)
        except NotPossible as error:
            return HTMLResponse(chat_page(secret, str(error)))
        return RedirectResponse("/chat", status_code=303)

    @app.get("/chat", response_class=HTMLResponse)
    def show_chat(request: Request):
        return chat_page(request.cookies.get(CHAT_COOKIE))

    @app.post("/chat/start")
    def start_chat():
        answer = RedirectResponse("/chat", status_code=303)
        answer.set_cookie(CHAT_COOKIE, chats.start(), httponly=True, samesite="strict")
        return answer

    @app.post("/chat", response_class=HTMLResponse)
    def say_in_chat(request: Request, text: str = Form("")):
        return in_chat(request, lambda secret: chats.say(secret, text))

    @app.post("/chat/person", response_class=HTMLResponse)
    def talk_to_a_person(request: Request):
        return in_chat(request, chats.want_a_person)

    @app.post("/chat/change", response_class=HTMLResponse)
    def change_summary(request: Request, field: str = Form("")):
        return in_chat(request, lambda secret: chats.change(secret, field))

    @app.post("/chat/confirm", response_class=HTMLResponse)
    def confirm_summary(request: Request):
        return in_chat(request, chats.confirm)

    @app.post("/alerts/{case_id}")
    def act_on_alert(case_id: int, account=Depends(allowed(ACTS_ON_ALERTS))):
        cases.danger_handled(case_id, account["person"])
        return RedirectResponse("/", status_code=303)

    def link(case):
        return f'<a href="/complaints/{case["id"]}">{case["number"]}</a>'

    def next_deadline(case):
        if not case["next"]:
            return "None"
        late = ' <span class="late">(late)</span>' if case["next_day"] < cases.today else ""
        return f"{case['next']} by {dates.in_words(case['next_day'])}{late}"

    def complaints_list(name):
        """Every complaint, or a handler's own. The nearest deadline is first, and closed complaints are last."""
        found = sorted((c for c in cases.complaints() if name in SEES_ALL or c["handler"] == name),
                       key=lambda c: (c["next_day"] or date.max, c["id"]))
        rows = []
        for case in found:
            number = link(case) if choices.may_open(name, case) else f'<span class="nowrap">{case["number"]}</span>'
            new = "<br><strong>New message</strong>" if any(not m["seen"] for m in case["more"]) else ""
            check = "<br>Check first" if case["status"] not in DONE and (
                case["check_first"] or not case["client"] or any(m["check_first"] for m in case["more"])) else ""
            rows.append([number + new + check, f'{client_name(case)}<br><span class="note">{escape(case["subject"])}</span>', escape(type_of(case)),
                         dates.in_words(case["arrived"].date()), next_deadline(case), escape(case["status"]), escape(choices.must_act(case))])
        waiting = sum(case["is_complaint"] is None for case in found)
        reading = f" The agent is still reading {waiting} of them." if waiting and cases.model_running else ""
        return (f"<p>{len(found)} complaint{'' if len(found) == 1 else 's'}. Today is {dates.in_words(cases.today)}.{reading}</p>\n"
                + (table(["Number", "Client", "Type", "Received", "Next deadline", "Status", "Who must act"], rows, "The complaints") if rows
                   else "<p>No complaints yet.</p>\n" if name in SEES_ALL else "<p>No complaint is yours yet. The Complaints Manager chooses the handler.</p>\n")
                + ("""<form method="post" action="/practice-emails"><button class="quiet">Add the practice emails</button></form>
""" if name in OPENS_CASES else ""))

    def type_of(case):
        return "Not read yet" if case["is_complaint"] is None or case["kind"] is None else case["kind"] or "Not known"

    def not_complaints():
        rows = [[f'<span class="nowrap">{case["number"]}</span>', client_name(case), dates.in_words(case["arrived"].date()),
                 f"<strong>{escape(case['subject'])}</strong><div class=\"words\">{escape(case['text'])}</div>",
                 f'<form method="post" action="/messages/{case["id"]}/complaint"><button class="quiet">This is a complaint</button></form>']
                for case in cases.all() if case["is_complaint"] == "no"]
        return "<h2>Not a complaint</h2>\n" + (
            "<p>The agent read these messages as something else. Please check, and answer them.</p>\n"
            + table(["Number", "Client", "Received", "Message", "Is the agent wrong?"], rows, "Messages that are not a complaint") if rows else "<p>None.</p>\n")

    def added_by(name):
        added = [case for case in cases.all() if case["added_by"] == name and case["is_complaint"] == "yes"]
        return "<h2>Complaints that you added</h2>\n" + (table(["Number", "Client", "Status", "Next deadline"], [
            [case["number"], client_name(case), escape(case["status"]), next_deadline(case)] for case in added], "Complaints that you added") if added
            else '<p>None. <a href="/add">Add a complaint</a> that came by phone, by letter or in person.</p>\n')

    # A complaint that did not come by email or chat

    def add_page(account, message="", typed=None):
        now = typed or {"name": "", "client_id": "", "day": cases.today.isoformat(), "how": "", "words": ""}
        ways = "".join(f"<option{' selected' if way == now['how'] else ''}>{way}</option>" for way in BY_HAND)
        return page("Add a complaint", f"""{shown_message(message)}<p>For a complaint that came by phone, by letter or in person. It gets the same deadlines as an email.</p>
<form method="post" action="/add" class="small">
<label>Client's full name<input name="name" value="{escape(now["name"])}" required maxlength="100"></label>
<label>Client ID, if known<input name="client_id" value="{escape(now["client_id"])}" maxlength="6" placeholder="FW1001"></label>
<label>When did they complain?<input name="day" type="date" value="{escape(now["day"])}" max="{cases.today.isoformat()}" required></label>
<label>How?<select name="how" required><option value="">Please choose</option>{ways}</select></label>
<label>What did the client say?<textarea name="words" rows="7" required maxlength="{dates.RULES["longest_message"] - 200}">{escape(now["words"])}</textarea></label>
<p class="note">Write it in the client's own words. If someone is in danger, call 999 first and tell your team leader.</p>
<button>Add this complaint</button></form>
""", account, tab="/add")

    @app.get("/add", response_class=HTMLResponse)
    def show_add(account=Depends(allowed(ADDS_COMPLAINTS))):
        return add_page(account)

    @app.post("/add", response_class=HTMLResponse)
    def add_complaint(name: str = Form(""), client_id: str = Form(""), day: str = Form(""), how: str = Form(""), words: str = Form(""),
                      account=Depends(allowed(ADDS_COMPLAINTS))):
        try:
            cases.log_by_hand(name, client_id, day, how if how in BY_HAND else "", words, account["person"])
        except NotPossible as error:
            return add_page(account, str(error), {"name": name, "client_id": client_id, "day": day, "how": how, "words": words})
        return RedirectResponse("/", status_code=303)

    @app.post("/messages/{case_id}/complaint")
    def this_is_a_complaint(case_id: int, account=Depends(allowed(SEES_NOT_COMPLAINTS))):
        try:
            cases.this_is_a_complaint(case_id, account["person"])
        except NotPossible:  # someone else pressed the button first
            pass
        return RedirectResponse("/", status_code=303)

    def data_complaints():
        found = [case for case in cases.complaints() if case["personal_data"] in ("yes", "unclear")]
        body = f"<p>{DATA_BREACH}</p>\n"
        for case in found:
            why = f'"{escape(case["data_line"])}"' if case["data_line"] else "The agent was not sure. Please check."
            body += f"<h2>{case['number']}, {client_name(case)}</h2>\n<p>{why}</p>\n{own_words(case)}"
            body += "".join(own_words(m) for m in case["more"])
        return body + ("" if found else "<p>None.</p>\n")

    # One complaint

    @app.post("/practice-emails")
    def practice_emails(account=Depends(allowed(OPENS_CASES))):
        for file in sorted(practice.glob("*.eml")):
            cases.box.put_in(file.stem, file.read_bytes())
        cases.take_in_new()
        return RedirectResponse("/", status_code=303)

    def case_page(case_id, account, message="", typed=None):
        """The 7 parts of section 7, in that order. `typed` keeps what the handler wrote when it could not be saved."""
        case = next((c for c in cases.complaints() if c["id"] == case_id), None)
        if not (choices.may_open(account["name"], case) if case else account["name"] in OPENS_CASES):
            raise NotAllowed(account)
        if not case:
            return HTMLResponse(page("Complaint", "<p>There is no complaint with this number.</p>", account), status_code=404)
        steps = history.timeline(case["client"]) if case["client"] else []
        evidence = Evidence(steps)
        parts = [("summary", "Summary", summary(case)),
                 ("attention", "Needs attention first", attention(case, account, evidence)),
                 ("timeline", "Timeline", timeline(steps, evidence)),
                 ("outcome", "Suggested outcome and payment", suggestion(case, evidence) + simple_case(case)),
                 *([("agent", "How the agent worked", how_the_agent_worked(case, evidence))] if case["agent"] else []),
                 ("words", "The client's own words", own_words(case) + "".join(
                     "<h3>New message</h3>\n" + own_words(more) for more in case["more"])),
                 ("letter", "Letter", letter(case, account, typed)),
                 ("decision", "Decision", decision(case, account, typed))]
        body = shown_message(message) + "".join(f'<section id="{name}" aria-labelledby="{name}-title"><h2 id="{name}-title">{title}</h2>\n{part}</section>\n'
                                                for name, title, part in parts)
        body += "<details><summary>Every step so far</summary>\n" + table(["Step", "Done by", "Result"], [
            [escape(str(r[k])) for k in ("step", "done_by", "result")] for r in cases.record(case_id)], "Every step so far") + "</details>\n" + (
                record_link(case) if account["name"] in READS_THE_RECORD else "") + evidence.panel()
        beside = '<div class="under" role="group" aria-label="Parts of this page">' + "".join(f'<a href="#{name}">{title}</a>' for name, title, _ in parts) + "</div>"
        return page(f"Complaint {case['number']}", body, account, refresh=case["drafting"] and not message, address=f"/complaints/{case_id}", parts=beside)

    # 1. Summary

    def summary(case):
        client = cases.clients.by_id.get(case["client"])
        happened, wants = in_short(case)
        rows = [("Client", f"{client_name(case)}<br><span class=\"note\">{escape(client['Client type'])}, {escape(client['Product'])}</span>" if client else "Not matched yet"),
                ("What happened", happened), ("What the client wants", wants), ("Type", escape(type_of(case))),
                ("Next deadline", next_deadline(case)), ("Status", escape(case["status"])),
                ("Handler", escape(names.get(case["handler"], "Not chosen yet")))]
        if case["keep_until"]:
            rows.append(("Keep this file until", f"{dates.in_words(case['keep_until'])}, 6 years after it closed (document 18)"))
        about = "" if not client else "<details><summary>About the client</summary>\n" + facts([
            ("Our contact", escape(client["Main contact"])), ("Email address on our record", escape(client["Email address"])),
            ("Phone number on our record", escape(str(client["Phone number"]))), ("How we matched them", escape(case["client_reason"]))]) + "</details>\n"
        return (f'<div class="green next"><p><strong>Next step:</strong> {escape(choices.next_step(case))}</p></div>\n' + facts(rows)
                + "<details><summary>All deadlines</summary>\n" + deadlines_table(case) + "</details>\n" + about)

    def in_short(case):
        """What happened and what the client wants, in the client's own words. Nothing is added to them."""
        chat = chats.of_complaint(case["id"]) if case["file"].endswith(".chat") else None
        details = chat["details"] if chat else {}
        happened = details.get("happened") or details.get("about") or case["complaint_line"]
        wants = details.get("wants") or case["wants"]
        return (f'"{escape(happened)}"' if happened else "See the client's own words below.",
                f'"{escape(wants)}"' if wants else "The client did not say, or the agent did not find it.")

    def deadlines_table(case):
        return table(["What", "By"], [
            ["Acknowledge", dates.in_words(case["acknowledge_by"])
             + (f". Sent on {dates.in_words(case['acknowledged'])}" if case["acknowledged"] else ". <strong>Not sent yet</strong>")],
            ["Short closing letter, if the client is happy", dates.in_words(case["short_letter_by"])],
            ["Next update to the client, every 2 weeks", "None. The complaint is closed" if case["status"] in DONE else dates.in_words(case["update_by"])
             + (f". Last update on {dates.in_words(case['client_told'])}" if case["client_told"] else "")],
            ["Final response", dates.in_words(case["final_response_by"])
             + (f" (8 weeks end on {dates.in_words(case['eight_weeks'])}, a closed day)"
                if case["eight_weeks"] != case["final_response_by"] else "")
             + (f". The letter that explains the delay was sent on {dates.in_words(case['delay_sent'])}" if case["delay_sent"] else "")
             + (f". The first answer was sent on {dates.in_words(case['first_response'])}" if case["first_response"] else "")]], kind="plain")

    # 2. Needs attention first

    def attention(case, account, evidence):
        """What a person must see before anything else: safety, support, what is missing, and what is not clear."""
        manages, case_id = account["name"] in OPENS_CASES, case["id"]
        lines, forms = [], ""
        if case["danger"] in ("yes", "unclear"):
            done = f"{escape(case['danger_handled'])} has acted on it." if case["danger_handled"] else "The team leader was told."
            said = f' The client wrote: "{escape(case["danger_line"])}"' if case["danger_line"] else ""
            lines.append(f"<strong>{'Someone may be in danger' if case['danger'] == 'yes' else 'The agent is not sure that everyone is safe'}.</strong> {done}{said}")
        if case["support"]:
            lines.append(f"The client needs extra support: {escape(', '.join(case['support']))}. Client Care was told.")
        if case["personal_data"] in ("yes", "unclear"):
            said = f' The client wrote: "{escape(case["data_line"])}"' if case["data_line"] else ""
            lines.append(f"This {'is' if case['personal_data'] == 'yes' else 'may be'} about personal data. The Data Protection Officer was told.{said}")
        lines += [escape(line) for line in case["check_first"].split("\n") if line]
        lines += [f"New message: {escape(line)}" for more in case["more"] for line in more["check_first"].split("\n") if line]
        for line in (case["suggestion"] or {}).get("attention", []):
            both = (f"<br>Read both: {evidence.rule(rule_source('second_approval_above'))} and {evidence.rule(rule_source('second_approval_above_newer'))}"
                    if line.startswith("Two documents") else "")
            lines.append(evidence.linked(line) + both)
        lines += [warning] if (warning := cases.warning(case)) else []
        if case["status"] not in DONE and cases.must_update(case):
            lines.append(time_to_update(case))
        lines += [escape(problem) for problem in {choices.waits_for(case)[1], choices.delay_waits_for(case)[1]} if problem]
        if not case["client"]:
            lines.append(f"We could not match this to one client. Please choose.<br>\n{escape(case['client_reason'])}")
            forms += "" if not manages else f"""<form method="post" action="/complaints/{case_id}/client"><label>Client ID
<input name="client_id" size="8" required pattern="[Ff][Ww][0-9]{{4}}"></label> <button>Choose this client</button></form>
"""
        elif manages and not case["acknowledged"] and OTHER_ADDRESS in case["check_first"]:
            ours = cases.clients.by_id[case["client"]]["Email address"]
            forms += f"""<form method="post" action="/complaints/{case_id}/sender-checked">
<button>I have checked. Send the acknowledgement to {escape(ours)}</button></form>
"""
        return ("".join(f'<p class="check">{line}</p>\n' for line in lines) or "<p>Nothing.</p>\n") + forms

    # 6. The letters

    def letter(case, account, typed):
        name, saved, closed = account["name"], case["decision"], case["status"] in DONE
        body = delay_letter(case, name)
        if case["drafting"]:
            body += '<p class="check">The agent is writing the final letter. This page shows it when it is ready.</p>\n'
        elif saved and saved["letter"]:
            if closed:
                body += f"<p>The letter was sent on {dates.in_words(case['letter_sent'])}.</p>\n" if case["letter_sent"] else "<p>The letter is not sent yet.</p>\n"
            if name == case["handler"] and not closed:
                body += (f'<label>{decisions.LETTER}<textarea name="letter" form="decide" rows="30">{escape((typed or saved)["letter"])}</textarea></label>\n'
                         '<p><button form="decide" class="quiet">Save the letter</button></p>\n')
            else:
                body += f'<div class="words">{escape(saved["letter"])}</div>\n'
            body += "" if closed else letter_checks(case)
        elif not closed:
            body += "<p>When the handler has saved a decision, the agent drafts the final letter.</p>\n"
        return body + letters_before(case)

    # 7. The decision: the handler, the corrections and the approval

    def decision(case, account, typed):
        name, saved, closed = account["name"], case["decision"], case["status"] in DONE
        body = f'<p><strong>{escape(case["status"])}.</strong> Handler: {escape(names.get(case["handler"], "not chosen yet"))}. Who must act: {escape(choices.must_act(case))}.</p>\n'
        if name in OPENS_CASES and not closed:
            body += who_handles(case)
        if saved:
            body += f"<h3>What the {'agent' if case['status'] in AGENT_CLOSED else 'handler'} decided</h3>\n" + table(["What", "Decision"], [
                ["Type", escape(saved["kind"])], ["Outcome", f"<strong>{escape(saved['outcome'])}</strong>"],
                ["Money lost", pounds(saved["lost"])], ["Interest", pounds(saved["interest"])], [decisions.UPSET, pounds(saved["upset"])],
                ["Total", f"<strong>{pounds(decisions.total(saved))}</strong>"
                 + (f". {PAID_TO_PAY if case['status'] == PAID_BY_AGENT else decisions.TO_PAY}" if closed and decisions.total(saved) else "")]], kind="plain")
        body += what_changed(case)
        if case["status"] == BY_AGENT and name in CHECKS_THE_AGENT:
            return body + check_the_agent(case)
        if closed:
            return body + (open_again_form(case) if name in OPENS_CASES else "")
        if Decimal(case["paid_before"]):
            body += (f'<p class="check">{pounds(case["paid_before"])} was approved for payment before this complaint was opened again. '
                     "Write only what the client gets on top of that. The approver is chosen from both amounts together.</p>\n")
        if name == case["handler"] and not case["drafting"]:
            body += handler_form(case, typed)
        body += ("" if case["drafting"] else approval_form(case, name)) + keep_informed(case, name)
        if name in OPENS_CASES:
            body += f"""<h3>Is this really a complaint?</h3>
<form method="post" action="/complaints/{case["id"]}/not-a-complaint"><button class="quiet">This is not a complaint</button></form>
"""
        return body

    def keep_informed(case, name):
        if case["is_complaint"] != "yes" or name != (case["handler"] or "complaints"):
            return ""
        return f"""<h3>Keep the client informed</h3>
<form method="post" action="/complaints/{case["id"]}/client-told"><p><label>What did you tell the client?
<textarea name="words" rows="2"></textarea></label></p><button class="quiet">I have updated the client</button>
<span class="note">Write to the client or call them first. The app does not send this.</span></form>
"""

    def delay_letter(case, name):
        """The fixed letter for 8 weeks without a final response."""
        waits_for, problem = choices.delay_waits_for(case)
        if not waits_for and not problem:
            return ""
        body = "<h3>Letter that explains the delay</h3>\n<p>The 8 weeks are ending or over, and there is no final response yet. The client must get this letter today.</p>\n"
        body += f'<div class="words">{escape(cases.letters.delay(case, "[The reason that is chosen below]"))}</div>\n'
        if problem:
            return body + f'<p class="check">{escape(problem)}</p>\n'
        if name not in waits_for:
            return body + f"<p>It waits for {escape(', '.join(names[n] for n in waits_for))}.</p>\n"
        reasons = "".join(f"<option>{escape(reason)}</option>" for reason in decisions.DELAYS)
        return body + f"""<form method="post" action="/complaints/{case["id"]}/delay"><p><label>Why does it take longer?
<select name="reason" required><option value="">Please choose</option>{reasons}</select></label></p><button>Approve and send this letter</button></form>
"""

    # Simple cases, which the agent closes by itself

    def simple_case(case):
        """The conditions, and which one stopped the agent. Nothing is shown when they were not checked."""
        found = case["simple"]
        if not found or not found["conditions"]:
            return ""
        result = "Yes" if found["fits"] else "No, so a person decides"
        paying = ""
        if found.get("to_pay"):
            paying = (f"<details><summary>May the agent pay this by itself? {'Yes' if found['pays'] else 'No, so a person decides'}</summary>\n"
                      "<p>Trial version. The agent may pay back a charge by itself only when every line says yes, and when the Complaints Manager "
                      "has switched this on.</p>\n"
                      + table(["Condition", "True?", "Why not"], [[escape(condition), "&#10003; Yes" if true else "<strong>No</strong>", escape(why)]
                                                                  for condition, true, why in found["to_pay"]], "May the agent pay this by itself?") + "</details>\n")
        return (f"<details><summary>Is this a simple case? {result}</summary>\n<p>The agent may close a complaint by itself only when every line says yes.</p>\n"
                + table(["Condition", "True?", "Why not"], [[escape(condition), "&#10003; Yes" if true else "<strong>No</strong>", escape(why)]
                                                            for condition, true, why in found["conditions"]], "Is this a simple case?") + "</details>\n" + paying)

    def second_check(case):
        if not case["needs_second_check"]:
            return ""
        if case["second_check"]:
            return f"Checked by {escape(case['second_check'])}"
        if case["status"] != BY_AGENT:
            return "Not needed any more, because it was opened again"
        return f"<strong>Second check needed</strong> by {dates.in_words(cases.check_by(case))}"

    def check_the_agent(case):
        agree = f"""<form method="post" action="/complaints/{case["id"]}/second-check"><button>I agree with the agent</button></form>
""" if cases.must_check(case) else ""
        return f"""<h3>Check what the agent did</h3>
<p>{second_check(case) or "The agent closed this by itself. A second check is not needed, but you can open it again."}</p>
{agree}{open_again_form(case)}"""

    def open_again_form(case):
        return f"""<form method="post" action="/complaints/{case["id"]}/open-again"><p><label>Why do you open it again?
<textarea name="reason" rows="2"></textarea></label></p><button class="quiet">Open again</button> Then you choose a handler, and a person decides.</form>
"""

    def letters_before(case):
        """Every letter that the client already has. The last one of a closed complaint is shown with its decision."""
        sent = [r for r in cases.record(case["id"]) if r["step"].startswith("12.") and r["done_by"] == RULE and r["full_answer"]]
        sent = sent[:-1] if case["status"] in DONE and case["letter_sent"] else sent
        return "".join(f'<details><summary>A letter that the client already has. {escape(r["result"])}</summary><div class="words">{escape(r["full_answer"])}</div></details>\n'
                       for r in sent)

    def closed_page(account, message=""):
        on, last = cases.closes_by_itself()
        body = shown_message(message)
        who = f" Switched {'on' if on else 'off'} by {escape(last['person'])}, {last['time'].replace('T', ' ')}." if last else ""
        body += f"""<p>Automatic closing: <strong>{"on" if on else "off"}</strong>.{who}</p>
<form method="post" action="/closed-by-agent" class="bar"><button class="quiet" name="switch" value="{"off" if on else "on"}">Switch automatic closing {"off" if on else "on"}</button>
<p class="note">{"When it is off, a simple case waits for you." if on else "A simple case that arrived while it was off still waits for a person."}</p></form>
<p>The first complaint that the agent closes, and every fifth one after it, needs your second check.</p>
"""
        plans, changed = cases.plans_its_steps()
        who = f" Chosen by {escape(changed['person'])}, {changed['time'].replace('T', ' ')}." if changed else ""
        body += f"""<h2>Small payments by the agent</h2>
<p>The agent pays small amounts: <strong>{"on" if cases.pays_by_itself()[0] else "off"}</strong>.</p>
<form method="post" action="/agent-pays" class="bar"><button class="quiet" name="switch" value="{"off" if cases.pays_by_itself()[0] else "on"}">Switch "The agent pays small amounts" {"off" if cases.pays_by_itself()[0] else "on"}</button>
<p class="note">Trial version. When it is on, the agent pays back a charge that we took by mistake, of 50 pounds or less with its interest, when all 10 conditions are true. It needs "The agent plans its steps" and automatic closing. The team leader checks the first payment and every fifth one. A wrong payment switches this and automatic closing off.</p></form>
<h2>Patterns the agent noticed</h2>
{"".join(f"<p>{escape(row['note'])} Noted on {dates.in_words(date.fromisoformat(row['day']))}.</p>" for row in cases.patterns()) or "<p>None yet. The agent writes a note when 3 or more complaints in 30 days have the same type and product.</p>"}
<h2>How the agent looks into a complaint</h2>
<p>Now: <strong>{"The agent plans its steps" if plans else "Fixed steps"}</strong>.{who}</p>
<form method="post" action="/agent-plans" class="bar"><button class="quiet" name="plans" value="{"no" if plans else "yes"}">Change to "{"Fixed steps" if plans else "The agent plans its steps"}"</button>
<p class="note">Trial version. With "The agent plans its steps", the AI model chooses what to look at next for each new complaint. With "Fixed steps", every complaint goes through the same steps. Complaints that were already looked into stay as they are.</p></form>
<h2>Complaints closed by the agent</h2>
"""
        rows = []
        for case in cases.closed_by_agent():
            evidence = "<br>".join(f"{escape(r['text'])}: {escape(r['record'])}, {escape(r['line'])}" for r in (case["suggestion"] or {}).get("reasons", []))
            rows.append([link(case), client_name(case), escape(type_of(case)), dates.in_words(case["closed_on"]), evidence, second_check(case),
                         escape(case["status"]), f'<a href="/complaints/{case["id"]}#decision">Open again</a>' if case["status"] == BY_AGENT else ""])
        return page("Closed by the agent", body + (table(["Number", "Client", "Type", "Closed on", "Evidence", "Second check", "Status", "Change"], rows, "Closed by the agent") if rows
                                                   else "<p>The agent has not closed a complaint yet.</p>\n"), account, tab="/closed-by-agent")

    @app.get("/closed-by-agent", response_class=HTMLResponse)
    def closed_by_agent(account=Depends(allowed(CHECKS_THE_AGENT))):
        return closed_page(account)

    @app.post("/closed-by-agent", response_class=HTMLResponse)
    def switch_closing(switch: str = Form(""), account=Depends(allowed(CHECKS_THE_AGENT))):
        if switch not in ("on", "off"):
            return closed_page(account, "Please choose on or off.")
        cases.switch(switch == "on", account["person"])
        return RedirectResponse("/closed-by-agent", status_code=303)

    @app.post("/complaints/{case_id}/colleague", response_class=HTMLResponse)
    def answer_the_agent(case_id: int, found: str = Form(""), text: str = Form(""), account=Depends(allowed(HANDLERS | OPENS_CASES))):
        case = cases.get(case_id)
        if not case or not choices.may_open(account["name"], case):
            raise NotAllowed(account)
        return act(case_id, account, lambda: cases.colleague_answered(case_id, found, text, account["person"]))

    @app.post("/agent-pays", response_class=HTMLResponse)
    def switch_paying(switch: str = Form(""), account=Depends(allowed(CHECKS_THE_AGENT))):
        if switch not in ("on", "off"):
            return closed_page(account, "Please choose on or off.")
        cases.switch_paying(switch == "on", account["person"])
        return RedirectResponse("/closed-by-agent", status_code=303)

    def paid_page(account, message=""):
        """Every payment that the agent approved by itself. The team leader checks the first one and every fifth one after it."""
        rows = []
        for case in cases.paid_by_agent():
            saved, checks = case["decision"] or {}, ""
            evidence = "<br>".join(f"{escape(r['text'])}: {escape(r['record'])}, {escape(r['line'])}" for r in (case["suggestion"] or {}).get("reasons", []))
            if cases.must_check_payment(case) and account["name"] == "teamleader":
                checks = f"""<form method="post" action="/paid-by-agent/{case["id"]}"><p><strong>Check needed</strong> by {dates.in_words(cases.check_by(case))}</p>
<label for="wrong-{case["id"]}">What is wrong (only for a wrong payment)</label><input id="wrong-{case["id"]}" name="reason">
<p class="bar"><button name="right" value="right">The payment is right</button> <button class="quiet" name="right" value="wrong">The payment is wrong</button></p></form>"""
            elif cases.must_check_payment(case):
                checks = f"<strong>Check needed</strong> by the team leader, by {dates.in_words(cases.check_by(case))}"
            else:
                checks = f"Checked by {escape(case['payment_check'])}" if case["payment_check"] else "No check needed"
            letter = f"<details><summary>The letter</summary><pre>{escape(saved.get('letter', ''))}</pre></details>" if saved.get("letter") else ""
            rows.append([escape(case["number"]), client_name(case), pounds(decisions.total(saved)) if saved else "Opened again",
                         dates.in_words(case["closed_on"]), evidence + letter, checks, escape(case["status"])])
        body = shown_message(message) + ("<p>Trial version. The agent pays back a charge that we took by mistake, of 50 pounds or less with its interest. "
                                         "The team leader checks the first payment and every fifth one after it, within 2 working days. "
                                         "A wrong payment switches automatic paying and automatic closing off.</p>\n")
        return page("Paid by the agent", body + (table(["Number", "Client", "Amount", "Paid on", "Evidence", "Check", "Status"], rows, "Paid by the agent")
                                                 if rows else "<p>The agent has not paid anything by itself yet.</p>\n"), account, tab="/paid-by-agent")

    @app.get("/paid-by-agent", response_class=HTMLResponse)
    def paid_by_agent(account=Depends(allowed(CHECKS_PAYMENTS))):
        return paid_page(account)

    @app.post("/paid-by-agent/{case_id}", response_class=HTMLResponse)
    def check_payment(case_id: int, right: str = Form(""), reason: str = Form(""), account=Depends(allowed({"teamleader"}))):
        try:
            cases.payment_checked(case_id, right, reason, account["person"])
        except NotPossible as error:
            return paid_page(account, str(error))
        return RedirectResponse("/paid-by-agent", status_code=303)

    # The link for the CRM

    @app.get("/link/updates")
    def for_the_crm(request: Request, after: int = 0):
        """Read only. The CRM asks for everything after the last number that it has."""
        if not updates.right_key(crm_key, request.headers.get("authorization")):
            return JSONResponse({"error": "no key"}, status_code=401)
        return {"updates": cases.updates_after(after)}

    @app.post("/agent-plans", response_class=HTMLResponse)
    def switch_planning(plans: str = Form(""), account=Depends(allowed(CHECKS_THE_AGENT))):
        if plans not in ("yes", "no"):
            return closed_page(account, "Please choose one of the two ways.")
        cases.switch_planning(plans == "yes", account["person"])
        return RedirectResponse("/closed-by-agent", status_code=303)

    # The record

    def record_link(case):
        return (f'<p><a href="/complaints/{case["id"]}/record">Save the record and the final letter as a PDF</a></p>\n' if case["status"] in DONE else "")

    def was_it_changed():
        """The codes of all entries are checked each time that the page opens."""
        if not (found := cases.changed_outside()):
            return "<p>&#10003; No entry was changed outside the app.</p>\n"
        number, why, entry = found
        where = f", {f'CMP-{entry["complaint"]:0>4}, ' if entry['complaint'] else ''}{entry['step']}, saved at {str(entry['time']).replace('T', ' ')}" if entry else ""
        return (f'<p class="alert"><strong>The record was changed outside the app.</strong> The first entry affected is number {number}{escape(where)}. {why} '
                "The entries before it are as the app saved them.</p>\n")

    @app.get("/record", response_class=HTMLResponse)
    def record_page(complaint: str = "", by: str = "", day: str = "", start: int = 0, account=Depends(allowed(READS_THE_RECORD))):
        number = re.fullmatch(r"\s*(?:CMP-?)?0*(\d{1,9})\s*", complaint, re.IGNORECASE)
        start = min(max(start, 0), 10 ** 9)
        entries, total = ([], 0) if complaint.strip() and not number else cases.entries(int(number[1]) if number else None, by, day, ENTRIES_ON_A_PAGE, start)
        people = "".join(f'<option{" selected" if who == by else ""}>{escape(who)}</option>' for who in cases.who_did_something())
        body = was_it_changed() + f"""<form method="get" action="/record" class="bar">
<label>Complaint<input name="complaint" value="{escape(complaint)}" placeholder="CMP-0001" size="12"></label>
<label>Done by<select name="by"><option value="">Everyone</option>{people}</select></label>
<label>Saved on<input name="day" type="date" value="{escape(day)}"></label><button>Show</button><a href="/record">Show everything</a></form>
<p>{f"{total} entr{'y' if total == 1 else 'ies'}, the newest first." if total else "No entries."}
<span class="note">"Saved at" is the clock of this computer. The app itself works as if today is {dates.in_words(cases.today)}.</span></p>
"""
        case = cases.get(int(number[1])) if number else None
        body += record_link(case) if case else ""
        body += table(STEP_COLUMNS, steps_of(entries), "The record") if entries else ""
        for words, there, begin in (("Newer entries", start > 0, max(start - ENTRIES_ON_A_PAGE, 0)), ("Older entries", start + len(entries) < total, start + ENTRIES_ON_A_PAGE)):
            if there:
                body += f'<a class="button quiet" href="/record?{escape(urlencode({"complaint": complaint, "by": by, "day": day, "start": begin}))}">{words}</a>\n'
        return page("Record", body, account, tab="/record")

    @app.get("/complaints/{case_id}/record", response_class=HTMLResponse)
    def record_to_save(case_id: int, account=Depends(allowed(READS_THE_RECORD))):
        """One page with the final letter and every step, to save as a PDF with the browser's own print window."""
        case = cases.get(case_id)
        if not case or case["status"] not in DONE:
            return HTMLResponse(page("Record", "<p>There is no closed complaint with this number.</p>", account, tab="/record"), status_code=404)
        entries, _ = cases.entries(case_id)
        letters = [e for e in reversed(entries) if e["step"].startswith("12.") and e["done_by"] == RULE and e["full_answer"]]
        body = """<div class="screen"><p><button type="button" data-print>Save as PDF</button></p>
<p class="note">A print window opens. Choose "Save as PDF" as the printer there.</p></div>
""" + facts([("Client", client_name(case)), ("Type", escape(type_of(case))), ("Received", dates.in_words(case["arrived"].date())),
             ("Status", escape(case["status"])), ("Outcome", escape(case["decision"]["outcome"])),
             ("Total payment", pounds(Decimal(case["paid_before"]) + decisions.total(case["decision"]))),
             ("Keep this file until", dates.in_words(case["keep_until"]) if case["keep_until"] else "The letter is not sent yet")]) + was_it_changed()
        for letter in letters or [None]:
            body += (f'<h2>{"Final letter" if letter is letters[-1] else "Earlier letter"}</h2>\n<p class="note">{escape(letter["result"])}</p>\n<div class="words">{escape(letter["full_answer"])}</div>\n'
                     if letter else "<p>No letter was sent yet.</p>\n")
        body += "<h2>Every step</h2>\n" + table(STEP_COLUMNS, steps_of(reversed(entries), open_all=True), "Every step", "list steps")
        return page(f"Record of complaint {case['number']}", body, account, tab="/record")

    @app.post("/complaints/{case_id}/second-check", response_class=HTMLResponse)
    def agree_with_the_agent(case_id: int, account=Depends(allowed(CHECKS_THE_AGENT))):
        return act(case_id, account, lambda: cases.checked_twice(case_id, account["person"]))

    @app.post("/complaints/{case_id}/open-again", response_class=HTMLResponse)
    def open_again(case_id: int, reason: str = Form(""), account=Depends(allowed(CHECKS_THE_AGENT))):
        return act(case_id, account, lambda: cases.open_again(case_id, reason, account["person"]))

    def letter_checks(case):
        """Each part that document 13 asks for, and anything that is not in the evidence."""
        checked = choices.check_letter(case)
        body = "<h3>Is the letter complete?</h3>\n" + table(["What document 13 asks for", "In the letter?"], [
            [escape(part), "&#10003; Yes" if there else "<strong>Missing</strong>"] for part, there in checked["parts"]], kind="plain")
        for what, found in (("Not in the evidence", checked["evidence"]), ("This may not be in a letter", checked["words"])):
            body += f'<p class="check"><strong>{what}:</strong> {escape("; ".join(found))}</p>\n' if found else ""
        return body + ("" if Letters.problems(checked) else "<p>Every name, date and amount in the letter is in the evidence.</p>\n")

    def who_handles(case):
        before = case["handled_before"]  # the other handler comes first in the list
        free = "".join(f'<option value="{h}"{" selected" if h == case["handler"] else ""}>{escape(names[h])}</option>'
                       for h in sorted(decisions.HANDLERS, key=lambda h: h == before) if h not in case["involved"])
        boxes = "".join(f'<label class="pick"><input type="checkbox" name="involved" value="{n}"{" checked" if n in case["involved"] else ""}> '
                        f"{escape(names[n])}</label>\n" for n in (*decisions.HANDLERS, *decisions.APPROVERS))
        choose = (f"""<form method="post" action="/complaints/{case["id"]}/handler"><p><label>Handler <select name="handler">{free}</select></label>
<button{"" if case["client"] else " disabled"}>Choose this handler</button>{"" if case["client"] else " Choose the client first."}</p></form>
""" if free else '<p class="check">Both handlers were involved, so nobody can handle this complaint yet.</p>\n')
        again = f"<p>{escape(names[before])} handled this complaint before it was opened again, so please choose another handler.</p>\n" if before else ""
        return f"""{again}{choose}<form method="post" action="/complaints/{case["id"]}/involved"><fieldset><legend>Who was involved in what the client complains about?</legend>
{boxes}<p class="note">These people cannot handle or approve this complaint.</p>
<button class="quiet">Save who was involved</button></fieldset></form>
"""

    def what_changed(case):
        """Both versions of everything that a person changed, and every choice of an approver."""
        changes, approvals = choices.history(case["id"])
        lines, seen = [], set()
        for c in changes:
            first, when = c["part"] not in seen, c["time"].replace("T", " ")
            seen.add(c["part"])
            if c["part"] == decisions.LETTER:
                line = (f"<details><summary>{when}: letter changed by {escape(c['person'])}</summary><p>Before:</p>"
                        f'<div class="words">{escape(c["before"]) or "Nothing"}</div></details>')
            elif first and c["part"] == decisions.UPSET:
                line = (f"{when}, {escape(c['part'])}: the agent suggested \"{escape(c['before'])}\". {escape(c['person'])} picked "
                        f"{escape(c['after'])}" + (f" because: {escape(c['reason'])}" if c["reason"] else "."))
            else:
                line = (f"{when}, {escape(c['part'])}: {'the agent suggested' if first else 'it was'} \"{escape(c['before'])}\". Changed by "
                        f"{escape(c['person'])} to \"{escape(c['after'])}\"" + (f" because: {escape(c['reason'])}" if c["reason"] else "."))
            lines.append(f"<li>{line}</li>\n")
        body = f"<h3>What a person changed</h3>\n<ul>{''.join(lines)}</ul>\n" if lines else ""
        if approvals:
            body += "<h3>Approval</h3>\n" + table(["When", "Who", "Choice", "Reason"], [
                [a["time"].replace("T", " "), escape(names[a["name"]]),
                 escape(a["choice"]) + (" (an earlier version, so it no longer counts)" if a["version"] != case["version"] and a["choice"] == "Approve" else ""),
                 escape(a["reason"])] for a in approvals])
        return body

    def handler_form(case, typed):
        now = typed or case["decision"] or decisions.start(case)
        band = (case["suggestion"] or {}).get("band") or "none"

        def options(values, chosen):
            missing = "" if chosen in values else '<option value="">Please choose</option>'
            return missing + "".join(f"<option{' selected' if v == chosen else ''}>{escape(v)}</option>" for v in values)

        def reason(part):
            return (f'<input name="{part}_reason" aria-label="Reason for the change" '
                    f'value="{escape((typed or {}).get(part + "_reason", ""))}">')

        def money(part, what):
            return f'<input name="{part}" size="10" inputmode="decimal" aria-label="{what}" value="{escape(now[part])}"> pounds'

        waits = ('<p class="check">This complaint is waiting for approval. If you change something, it comes back to you, and everyone '
                 "must approve it again.</p>\n" if case["status"] == WAITING else "")
        not_yet = ("" if case["status"] == WAITING else "Save your decision first." if not case["decision"] else None)
        send = "" if not_yet == "" else f"""<form method="post" action="/complaints/{case["id"]}/send">
<button{" disabled" if not_yet else ""}>Send for approval</button> {not_yet or "The app chooses who must approve, from the total amount."}</form>
"""
        letter = ("<p>The letter is in the part above. This button saves it too.</p>" if case["decision"]
                  else "<p>When you have saved your decision, the agent drafts the final letter.</p>")
        again = (f"""<form method="post" action="/complaints/{case["id"]}/write-again"><button class="quiet">Write the letter again</button>
The agent makes a new draft, in place of this letter.</form>
""" if case["decision"] and case["status"] != WAITING else "")
        happy = (case["decision"] or {}).get("happy")
        if happy:
            again = again.replace("Write the letter again", "Write the usual letter instead").replace(
                "The agent makes a new draft, in place of this letter.", "Use this when the client is not happy after all.")
        short = ""
        if happy:
            short = f"<p>The client was happy on {dates.in_words(date.fromisoformat(happy['day']))}: {escape(happy['how'])}. This is the short closing letter.</p>\n"
        elif case["decision"] and case["status"] != WAITING and not case["first_response"]:
            last = dates.in_words(case["short_letter_by"])
            in_time = cases.today <= case["short_letter_by"]
            short = f"""<h3>Is the client already happy with this outcome?</h3>
<p>{f"Until {last}, the 3rd working day, a short closing letter is enough." if in_time else f"The short closing letter was possible until {last}, the 3rd working day."}</p>
""" + (f"""<form method="post" action="/complaints/{case["id"]}/happy"><p><label>When did the client say so?
<input name="day" type="date" value="{cases.today.isoformat()}" required></label></p>
<p><label>How did they tell us, and what did they say?<textarea name="how" rows="2" required></textarea></label></p>
<button class="quiet">The client is happy. Prepare the short letter</button></form>
""" if in_time else "")
        return f"""<h3>Your decision</h3>
<p>The agent's suggestions are filled in. Keep them, or change them and write why.</p>
{waits}<form method="post" id="decide" action="/complaints/{case["id"]}/decision">""" + table(["What", "Your decision", "Why you changed it"], [
            ["Type", f'<select name="kind" aria-label="Type">{options(decisions.TYPES, now["kind"])}</select>', reason("kind")],
            ["Outcome", f'<select name="outcome" aria-label="Outcome">{options(decisions.OUTCOMES, now["outcome"])}</select>', reason("outcome")],
            ["Money lost", money("lost", "Money lost"), reason("lost")],
            ["Interest", money("interest", "Interest"), reason("interest")],
            [f"{decisions.UPSET}<br><span class=\"note\">Suggested band: {escape(band)}</span>", money("upset", decisions.UPSET),
             reason("upset") + '<br><span class="note">Needed only for an amount outside the band</span>']], kind="decide") + f"""
{letter}
<button{' class="quiet"' if case["decision"] else ""}>Save my decision</button></form>
{again}{short}{send}"""

    def approval_form(case, name):
        if case["status"] != WAITING:
            return ""
        own, yours = name == case["handler"], name in choices.waits_for(case)[0]
        if not own and not yours:
            return ""
        off = "" if yours else " disabled"
        return f"""<h3>Approve or send back</h3>
{f"<p>{decisions.OWN_CASE}</p>" if own else "<p>You cannot change the amount or the letter. If something is wrong, send it back.</p>"}
<form method="post" action="/complaints/{case["id"]}/approval"><input type="hidden" name="version" value="{case["version"]}">
<p><label>Reason, needed when you send it back<textarea name="reason" rows="3"{off}></textarea></label></p>
<button name="choice" value="Approve"{off}>Approve</button> <button class="quiet" name="choice" value="Send back"{off}>Send back</button></form>
"""

    def suggestion(case, evidence):
        """The outcome and the payment, each reason with a link to its exact line."""
        found = case["suggestion"]
        if not found:
            return f"<p>{'Choose the client first.' if not case['client'] else 'The agent has not looked into this complaint yet.'}</p>\n" + found_by_the_agent(case)
        if found.get("failed"):
            return '<p class="check">The agent could not finish this step. A person must check it.</p>\n' + found_by_the_agent(case)
        body = f'<p>Suggested by the agent: <strong>{escape(found["outcome"])}</strong>.</p>\n'
        if found["reasons"]:
            body += table(["Reason", "Found by", "Evidence", "The rule"], [
                [evidence.linked(r["text"]), escape(r["by"]), evidence.record(r["record"]), evidence.rule(r["rule"]) if r["rule"] else "None found"]
                for r in found["reasons"]], "The reasons")
        if found["money"]:
            total = pounds(Decimal(found["lost"]) + Decimal(found["interest"]))
            body += "<h3>Money lost and interest</h3>\n" + table(["Evidence", "Why", "To put back", "How the interest is worked out"], [
                [evidence.record(row[0]), *(escape(cell) for cell in row[1:])] for row in found["money"]], "Money lost and interest")
            body += f"<p>Together: {total}, before any payment for upset and trouble. The rule: {evidence.rule(rule_source('interest_above_base_rate'))}</p>\n"
        if found["band"]:
            body += (f"<h3>Upset and trouble</h3>\n<p>Suggested band: <strong>{escape(found['band'])}</strong>. "
                     f"{escape(found['band_reason'])}</p>\n<p class=\"note\">The handler picks the amount.</p>\n")
        if found["others"]:
            body += "<h3>Other mistakes in the records</h3>\n<p>The client may not have mentioned these.</p>\n" + "".join(
                f"<p>{evidence.linked(line)}</p>\n" for line in found["others"])
        return body + found_by_the_agent(case)

    def how_the_agent_worked(case, evidence):
        """The goal, the plan and every step that the agent chose, with its reason and what it found. Refused steps are shown too."""
        work = case["agent"]
        turns = work["turns"]
        ending = planning.ENDINGS.get(work["ending"], "The agent is still working on this complaint")
        plan = "".join(f"<li>{escape(line)}</li>" for line in (turns[-1]["plan"] if turns else []))
        body = (f'<p class="note">Trial version. The AI model chose these steps by itself, and it can be wrong. Days, money, closing and '
                f'paying are checked by fixed rules.</p>\n<p>Goal: {escape(work["goal"])}</p>\n<p><strong>{escape(ending)}.</strong></p>\n')
        if case["waiting"]:
            body += (f'<p><strong>Waiting for the client.</strong> Question sent on {dates.in_words(date.fromisoformat(case["waiting"]))}: '
                     f'{escape(planning.QUESTIONS[work["waiting"]])} A person gets the complaint if no reply comes in {planning.DAYS_FOR_A_REPLY} working days.</p>\n')
        requests = work.get("requests", [])
        if case["at_colleague"]:
            body += f"""<div class="check"><p><strong>The agent asks you for one thing:</strong> {escape(requests[-1]["text"])}</p>
<form method="post" action="/complaints/{case["id"]}/colleague"><label for="found-text">What you found (leave empty for "Not found")</label>
<textarea id="found-text" name="text" rows="2"></textarea>
<p class="bar"><button name="found" value="Found">Found</button> <button class="quiet" name="found" value="Not found">Not found</button></p>
<p class="note">Asked on {dates.in_words(date.fromisoformat(case["at_colleague"]))}. This stays inside the company. With no answer in {planning.DAYS_FOR_A_COLLEAGUE} working days, a person takes over the whole complaint.</p></form></div>
"""
        for request in requests:
            if request["found"] is not None:
                body += (f'<p>The agent asked a colleague: {escape(request["text"])}<br>Answer: '
                         f'{"Found. " + escape(request["answer"]) if request["found"] else "Not found."}</p>\n')
        for check in work.get("checks", []):
            body += f'<p>{"Own check" if check["ok"] else "Own check found a problem"}: {escape(check["text"])}</p>\n'
        for before in work.get("earlier", []):
            body += (f'<p>Earlier suggestion of the agent: <strong>{escape(before["outcome"])}</strong>. {escape(before["reason"])}<br>'
                     f'Sent back by an approver, because: {escape(before["sent_back"])}</p>\n')
        for reply in work.get("replies", []):
            body += (f'<p>The agent asked: {escape(planning.QUESTIONS[reply["question"]])}<br>The client replied: '
                     f'{escape(reply["text"])}</p>\n')
        rows = [[str(number), escape(planning.STEPS.get(turn["step"], ("", turn["step"]))[1]) + (f"<br>{escape(turn['detail'])}" if turn["detail"] else ""),
                 escape(turn["reason"]), "<strong>Not allowed.</strong> " + escape(turn["result"]) if turn["refused"]
                 else "<br>".join(evidence.linked(line) for line in turn["result"].split("\n"))]
                for number, turn in enumerate(turns, 1)]
        body += table(["No.", "Step the agent chose", "Its reason", "What the step gave"], rows, "The steps of the agent") if rows else ""
        return body + (f"<details><summary>The agent's last plan</summary><ol>{plan}</ol></details>\n" if plan else "")

    def timeline(steps, evidence):
        """What happened, and the money. Fixed rules only, so nothing here comes from the AI model."""
        if not steps:
            return "<p>There is nothing on record. If the client is not chosen yet, choose the client first.</p>\n"
        return "<p>Worked out by fixed rules, not by the AI model.</p>\n" + table(
            ["Date", "What happened", "Working days used", "Allowed", "Mistakes and notes", "Evidence"],
            [[dates.in_words(s.day), escape(s.what), "" if s.used is None else str(s.used),
              "" if s.allowed is None else f'{s.allowed}<br>{evidence.rule(cases.suggestions.rule_of(s))}',
              "<br>".join([f"<strong>{evidence.linked(m)}</strong>" for m in s.mistakes] + [evidence.linked(n) for n in s.notes]), evidence.record(s.id)]
             for s in steps], "Timeline")

    def found_by_the_agent(case):
        """The first reading, with the client's words behind it."""
        corrected = next((c["before"] for c in choices.history(case["id"])[0] if c["part"] == "Type"), None)
        rows = [["Type", escape(corrected or type_of(case)), escape(case["kind_line"] or "")]]
        if case["complaint_line"]:
            rows.insert(0, ["Is it a complaint?", "Yes", escape(case["complaint_line"])])
        return "<h3>How the agent read the message</h3>\n" + table(["What", "Suggested by the agent", "The client's words"], rows, "How the agent read the message")

    # The causes, for the report every 3 months

    @app.get("/causes", response_class=HTMLResponse)
    def show_causes(start: str = "", cause: str = "", kind: str = "", account=Depends(allowed(SEES_CAUSES))):
        this = cases.today.replace(day=1)
        months = [causes.month_after(this, -n) for n in range(0, 15)]
        first = next((m for m in months if m.isoformat()[:7] == start), causes.month_after(this, -3))
        end = causes.month_after(first, 3)
        found = [(case, causes.cause(case, history.timeline(case["client"]) if case["client"] else [])) for case in cases.complaints()
                 if case["is_complaint"] == "yes" and first <= case["arrived"].date() < end]
        counts = {}
        for case, why in found:
            counts.setdefault(why, []).append(type_of(case))
        types = sorted({t for all_types in counts.values() for t in all_types})
        named = {why: len(all_types) for why, all_types in counts.items()}

        def number(n, why="", kind=""):
            chosen = "&amp;".join(f"{key}={quote(value)}" for key, value in (("start", first.isoformat()[:7]), ("cause", why), ("kind", kind)) if value)
            return f'<a href="/causes?{chosen}#list">{n}</a>' if n else "0"

        body = '<form method="get" action="/causes" class="bar"><label>3 months from<select name="start">' + "".join(
            f'<option value="{m.isoformat()[:7]}"{" selected" if m == first else ""}>{m:%B %Y}</option>' for m in months) + "</select></label><button>Show</button></form>\n"
        body += f"<h2>{first:%B %Y} to {causes.month_after(first, 2):%B %Y}</h2>\n"
        if not found:
            return page("Causes", body + "<p>No complaints arrived in these months.</p>\n", account, tab="/causes")
        best = causes.top(named)
        body += "<h3>Top 3 causes</h3>\n" + (f'<ol class="top3">{"".join(f"<li>{escape(why)}: {number(n, why)}</li>" for why, n in best)}</ol>\n' if best
                                                     else "<p>No mistake of ours was found yet.</p>\n")
        rows = [[escape(why), *(number(all_types.count(t), why, t) for t in types), number(len(all_types), why)]
                for why, all_types in sorted(counts.items(), key=lambda c: (-len(c[1]), c[0]))]
        rows.append(["<strong>All causes</strong>", *(number(sum(all_types.count(t) for all_types in counts.values()), kind=t) for t in types), number(len(found))])
        body += "<h3>Every cause, by type of complaint</h3>\n" + table(["Cause", *types, "All types"], rows, "Causes by type")
        body += ('<p class="note">The cause is the first mistake in the records that the complaint is about. Fixed rules find it. Each complaint counts once, '
                 "in the month in which it arrived.</p>\n")
        shown = [(case, why) for case, why in found if (not cause or why == cause) and (not kind or type_of(case) == kind)]
        what = ", ".join(filter(None, (cause, kind))) or "All complaints in these months"
        body += f'<h2 id="list">{escape(what)}: {len(shown)}</h2>\n' + table(["Number", "Client", "Type", "Cause", "Received", "Status"], [
            [link(case) if choices.may_open(account["name"], case) else case["number"], client_name(case), escape(type_of(case)), escape(why),
             dates.in_words(case["arrived"].date()), escape(case["status"])] for case, why in shown], "The complaints behind the number")
        return page("Causes", body, account, tab="/causes")

    @app.get("/complaints/{case_id}", response_class=HTMLResponse)
    def complaint(case_id: int, account=Depends(allowed(HANDLERS | APPROVERS))):
        shown = case_page(case_id, account)
        case = cases.get(case_id)
        reads = "complaints" if case and case["status"] == CLOSED else case and case["handler"] or "complaints"
        if case and account["name"] == reads:  # "New message" stays until the person who must read it opens it
            cases.seen(case_id)
        return shown

    def act(case_id, account, action, typed=None):
        """Does what a person asked, and shows the page again. When it is not possible, the page says why."""
        try:
            action()
        except NotPossible as error:
            case = cases.get(case_id)
            if not case or not choices.may_open(account["name"], case):
                raise NotAllowed(account, str(error))
            return case_page(case_id, account, str(error), typed)
        return RedirectResponse(f"/complaints/{case_id}#decision", status_code=303)

    @app.post("/complaints/{case_id}/handler", response_class=HTMLResponse)
    def choose_handler(case_id: int, handler: str = Form(""), account=Depends(allowed(OPENS_CASES))):
        return act(case_id, account, lambda: choices.choose_handler(case_id, handler, account))

    @app.post("/complaints/{case_id}/involved", response_class=HTMLResponse)
    def mark_involved(case_id: int, involved: list[str] = Form([]), account=Depends(allowed(OPENS_CASES))):
        return act(case_id, account, lambda: choices.mark_involved(case_id, involved, account))

    @app.post("/complaints/{case_id}/decision", response_class=HTMLResponse)
    def save_decision(case_id: int, account=Depends(person), kind: str = Form(""), outcome: str = Form(""), lost: str = Form(""),
                      interest: str = Form(""), upset: str = Form(""), letter: str = Form(""), kind_reason: str = Form(""),
                      outcome_reason: str = Form(""), lost_reason: str = Form(""), interest_reason: str = Form(""), upset_reason: str = Form("")):
        new = {"kind": kind, "outcome": outcome, "lost": lost, "interest": interest, "upset": upset, "letter": letter}
        reasons = {"kind": kind_reason, "outcome": outcome_reason, "lost": lost_reason, "interest": interest_reason, "upset": upset_reason}
        return act(case_id, account, lambda: choices.save(case_id, new, reasons, account),
                   new | {f"{part}_reason": why for part, why in reasons.items()})

    @app.post("/complaints/{case_id}/send", response_class=HTMLResponse)
    def send_for_approval(case_id: int, account=Depends(person)):
        return act(case_id, account, lambda: choices.send(case_id, account))

    @app.post("/complaints/{case_id}/write-again", response_class=HTMLResponse)
    def write_again(case_id: int, account=Depends(person)):
        return act(case_id, account, lambda: choices.write_again(case_id, account))

    @app.post("/complaints/{case_id}/happy", response_class=HTMLResponse)
    def client_is_happy(case_id: int, day: str = Form(""), how: str = Form(""), account=Depends(person)):
        return act(case_id, account, lambda: choices.client_is_happy(case_id, day, how, account))

    @app.post("/complaints/{case_id}/client-told", response_class=HTMLResponse)
    def client_told(case_id: int, words: str = Form(""), account=Depends(person)):
        return act(case_id, account, lambda: choices.tell_client(case_id, words, account))

    @app.post("/complaints/{case_id}/delay", response_class=HTMLResponse)
    def approve_delay(case_id: int, reason: str = Form(""), account=Depends(person)):
        return act(case_id, account, lambda: choices.approve_delay(case_id, reason, account))

    @app.post("/complaints/{case_id}/approval", response_class=HTMLResponse)
    def approve_or_send_back(case_id: int, version: int = Form(0), choice: str = Form(""), reason: str = Form(""), account=Depends(person)):
        return act(case_id, account, lambda: choices.decide(case_id, version, choice, reason, account))

    # For approval, and who is away

    def approvals_page(account, message=""):
        name = account["name"]
        rows = [[link(case), client_name(case), escape(case["decision"]["outcome"]), pounds(decisions.total(case["decision"])),
                 escape(names[case["handler"]]), dates.in_words(case["final_response_by"])]
                for case in sorted(choices.waiting(name), key=lambda c: (c["final_response_by"], c["id"]))]
        body = shown_message(message)
        body += (table(["Number", "Client", "Outcome", "Total", "Handler", "Final response by"], rows, "Complaints for your approval") if rows
                 else "<p>No complaint waits for your approval.</p>\n")
        late = choices.delays(name)
        body += ("<h2>Letters that explain a delay</h2>\n<p>The 8 weeks are ending or over, and there is no final response yet. Each client must get this letter today.</p>\n"
                 + table(["Number", "Client", "Final response by"], [[link(c), client_name(c), dates.in_words(c["final_response_by"])] for c in late]) if late else "")
        marked, shown = choices.away_list(), []
        for who in decisions.APPROVERS if name in OPENS_CASES else (name,):
            row = marked.get(who)
            away = bool(row and row["away"])
            shown.append([escape(names[who]), "Away" if away else "Here",
                          f"{escape(row['marked_by'])}, {row['time'].replace('T', ' ')}" if row else "",
                          f'<form method="post" action="/away"><input type="hidden" name="who" value="{who}">'
                          f'<button class="quiet" name="away" value="{"no" if away else "yes"}">{"Mark as back" if away else "Mark as away"}</button></form>'])
        body += ("<h2>Who is away</h2>\n<p>When the team leader or the Complaints Manager is away, the Head of Customer Services approves for them. "
                 "When a Head is away, the complaint waits.</p>\n" + table(["Name", "Now", "Marked by", "Change"], shown, kind="plain"))
        return page("For approval", body, account, tab="/approvals")

    @app.get("/approvals", response_class=HTMLResponse)
    def approvals(account=Depends(allowed(APPROVERS))):
        return approvals_page(account)

    @app.post("/away", response_class=HTMLResponse)
    def mark_away(who: str = Form(""), away: str = Form(""), account=Depends(allowed(APPROVERS))):
        try:
            choices.mark_away(who, away == "yes", account)
        except NotPossible as error:
            return approvals_page(account, str(error))
        return RedirectResponse("/approvals", status_code=303)

    @app.post("/complaints/{case_id}/not-a-complaint", response_class=HTMLResponse)
    def this_is_not_a_complaint(case_id: int, account=Depends(allowed(OPENS_CASES))):
        try:
            cases.this_is_not_a_complaint(case_id, account["person"])
        except NotPossible as error:
            return case_page(case_id, account, str(error))
        return RedirectResponse("/", status_code=303)

    @app.post("/complaints/{case_id}/client", response_class=HTMLResponse)
    def choose_client(case_id: int, client_id: str = Form(""), account=Depends(allowed(OPENS_CASES))):
        try:
            cases.choose_client(case_id, client_id, account["person"])
        except NotPossible as error:
            return case_page(case_id, account, str(error))
        return RedirectResponse(f"/complaints/{case_id}", status_code=303)

    @app.post("/complaints/{case_id}/sender-checked", response_class=HTMLResponse)
    def sender_checked(case_id: int, account=Depends(allowed(OPENS_CASES))):
        try:
            cases.sender_checked(case_id, account["person"])
        except NotPossible as error:
            return case_page(case_id, account, str(error))
        return RedirectResponse(f"/complaints/{case_id}", status_code=303)

    # The Tests page

    def tests_page(account, message=""):
        runs = tests.runs()
        running = any(run["state"] == "Running" for run in runs)
        body = shown_message(message)
        sets = tests.sets()
        choose = '<label>Messages\n<select name="name">' + "".join(f"<option>{escape(name)}</option>" for name in sets) + "</select></label>\n"
        body += f"""<p>This runs one set of messages the whole way, from reading to the suggested outcome, and marks every part.
It uses a separate copy of the app, so your complaints do not change. While it runs, other questions to the AI model are slower.</p>
<form method="post" action="/tests" class="bar">{choose}<label>"Today" in this test
<input name="today" type="date" value="{cases.today.isoformat()}" required></label>
<button{" disabled" if running else ""}>Run these messages</button>
<p class="note">The right answers belong to {dates.in_words(TODAY)}. With another day, the interest and some outcomes differ.</p></form>
<p>The 24 fixed checks, K1 to K24, are single situations with one right result, such as two approvers for 2,500.01 pounds. For K1, switch Wi-Fi off first.</p>
<form method="post" action="/tests/checks" class="bar"><button{" disabled" if running else ""}>Run the 24 fixed checks</button></form>
"""
        rows = [[f'<a href="/tests/{run["id"]}">Test {run["id"]}</a>', escape(run["kind"]), escape(run["started"].replace("T", " ")), escape(run["model"]),
                 f"{run['done']} of {run['total']}", escape(run["state"])] for run in runs]
        body += "<h2>Test runs</h2>\n" + (table(["Test", "What", "Started", "AI model", "Done", "State"], rows, "Test runs") if rows else "<p>None yet.</p>\n")
        return page("Tests", body, account, refresh=running, address="/tests", tab="/tests")

    @app.get("/tests", response_class=HTMLResponse)
    def show_tests(account=Depends(allowed(RUNS_TESTS))):
        return tests_page(account)

    @app.post("/tests", response_class=HTMLResponse)
    def run_tests(today: str = Form(""), name: str = Form(testing.PRACTICE), account=Depends(allowed(RUNS_TESTS))):
        try:
            tests.start(date.fromisoformat(today), name)
        except testing.CannotRun as error:
            return tests_page(account, str(error))
        except ValueError:
            return tests_page(account, "Please choose a day.")
        return RedirectResponse("/tests", status_code=303)

    @app.post("/tests/checks", response_class=HTMLResponse)
    def run_checks(account=Depends(allowed(RUNS_TESTS))):
        try:
            tests.start_checks(cases.today)
        except testing.CannotRun as error:
            return tests_page(account, str(error))
        return RedirectResponse("/tests", status_code=303)

    def report(run_id, account, message=""):
        run = next((run for run in tests.runs() if run["id"] == run_id), None)
        if not run:
            return HTMLResponse(page("Tests", "<p>There is no test with this number.</p>", account, tab="/tests"), status_code=404)
        results = tests.results(run_id)
        if run["kind"] == testing.CHECKS:
            return checks_report(run, results, account)
        body = shown_message(message)
        body += (f"<p>{escape(run['kind'])}. Started {escape(run['started'].replace('T', ' '))}. AI model: {escape(run['model'])}. \"Today\" in this test: "
                 f"{dates.in_words(date.fromisoformat(run['today']))}. {run['done']} of {run['total']} messages. {escape(run['state'])}.</p>\n"
                 f'{SAVE_AS_PDF}\n')
        body += "<h2>Scores</h2>\n" + table(["Part", "Kind", "Right", "Pass mark", "Reached?"], [
            [escape(part), testing.KINDS[part][0], f"{passed} of {marked}", testing.KINDS[part][1], ("Yes" if reached else "<strong>No</strong>") if marked else "Not marked"]
            for part, passed, marked, reached in testing.scores(results)])
        if other := tests.other_way(run):
            both = {found["kind"]: testing.scores(tests.results(found["id"])) for found in (run, other)}
            body += "<h2>Fixed steps and the agent that plans, side by side</h2>\n" + table(["Part", "Fixed steps", "The agent plans"], [
                [escape(one[0]), f"{one[1]} of {one[2]}", f"{two[1]} of {two[2]}"] for one, two in zip(both[testing.PRACTICE], both[testing.PLANNED])])
        body += "<h2>Mistakes that may never happen</h2>\n" + table(["Mistake", "How many"], [
            [escape(what), f"<strong>{len(found)}: {escape(', '.join(found))}</strong>" if found else "0"] for what, found in tests.never(results)])
        body += f"<p>{escape(tests.checks_in_short())}</p>\n"
        rows = [[row["message"], escape(row["part"]), escape(row["expected"]), escape(row["said"]), mark_of(row), escape(row["why"]), change_form(row)] for row in results]
        body += "<h2>Every part of every message</h2>\n" + table(
            ["Message", "Part", "Expected", "What the app said", "Result", "Reason or the client's words", "Confirm or change"], rows, "Every part of every message", "list marks")
        return page(f"Test {run_id}", body, account, tab="/tests")

    def mark_of(row):
        changed = f"<br>Suggested: {row['suggested']}. {escape(row['changed_by'])}: {escape(row['reason'] or 'confirmed')}" if row["changed_by"] else ""
        return (row["result"] if row["result"] == "Pass" else f"<strong>{row['result']}</strong>") + changed

    def change_form(row):
        choose = "".join(f"<option>{result}</option>" for result in dict.fromkeys((row["result"] if row["result"] != checks.NOT_DONE else "Pass", "Pass", "Fail")))
        return (f'<form method="post" action="/tests/results/{row["id"]}"><select name="result" aria-label="Result">{choose}</select> '
                '<input name="reason" aria-label="Reason" placeholder="Reason" size="18"> <button class="quiet">Save</button></form>')

    def checks_report(run, results, account):
        count = {result: sum(row["result"] == result for row in results) for result in ("Pass", "Fail", checks.NOT_DONE)}
        body = (f"<p>Started {escape(run['started'].replace('T', ' '))}. {run['done']} of {run['total']} checks. {escape(run['state'])}. "
                f"<strong>{count['Pass']} passed, {count['Fail']} failed, {count[checks.NOT_DONE]} not done.</strong></p>\n"
                f'<p class="note">Decided by "{checks.GIVEN}": the answers of the AI model were given by the test, so that only the rule is checked. '
                f'Decided by "{checks.MODEL}": {escape(run["model"])} read and wrote.</p>\n{SAVE_AS_PDF}\n')
        body += table(["Check", "Situation", "What must happen", "What the app did", "Result", "Decided by", "Confirm or change"], [
            [row["message"], escape(row["part"]), escape(row["expected"]), escape(row["said"]), mark_of(row), escape(row["why"]), change_form(row)] for row in results], "The fixed checks", "list marks")
        return page(f"Test {run['id']}: the 24 fixed checks", body, account, tab="/tests")

    @app.get("/tests/{run_id}", response_class=HTMLResponse)
    def show_report(run_id: int, account=Depends(allowed(RUNS_TESTS))):
        return report(run_id, account)

    @app.post("/tests/results/{result_id}", response_class=HTMLResponse)
    def change_result(result_id: int, result: str = Form(""), reason: str = Form(""), account=Depends(allowed(RUNS_TESTS))):
        try:
            run_id = tests.change(result_id, result, reason, account["person"])
        except testing.CannotRun as error:
            return tests_page(account, str(error))
        return RedirectResponse(f"/tests/{run_id}", status_code=303)

    # The practice mailbox, where a person plays the client. It needs no sign-in.

    def mailbox_page(address="", message=""):
        inside = address.strip().lower().endswith("@fernhaven.example")  # notes between staff are not for clients
        letters = cases.box.sent_to(address) if address and not inside else []
        shown = "".join(f'<h3>{escape(m["subject"])}</h3>\n<p class="note">{dates.in_words(m["date"].date())}</p>\n'
                        f'<div class="words">{escape(m["text"])}</div>\n' + "".join(
                            f'<details><summary>Attached: {escape(name)}</summary><div class="words">{escape(text)}</div></details>\n'
                            for name, text in m["attachments"]) for m in letters)
        if address and not letters:
            shown = "<p>No emails for this address yet.</p>"
        return page("Practice mailbox", f"""<p>Practice mailbox. No real email is sent.</p>
{shown_message(message)}<h2>Write as a client</h2>
<form method="post" action="/mailbox" class="small">
<label>Your name<input name="name" required></label>
<label>Your email address<input name="address" type="email" required></label>
<label>Subject<input name="subject" required></label>
<label>Message<textarea name="text" rows="8" required></textarea></label>
<button>Send to Fernhaven</button></form>
<h2>Read what we sent</h2>
<form method="get" action="/mailbox" class="bar"><label>Email address
<input name="address" type="email" size="36" value="{escape(address)}" required></label><button class="quiet">Show</button></form>
{shown}""", about="Practice mailbox")

    @app.get("/mailbox", response_class=HTMLResponse)
    def read_mailbox(address: str = ""):
        return mailbox_page(address)

    @app.post("/mailbox", response_class=HTMLResponse)
    def write_email(name: str = Form(""), address: str = Form(""), subject: str = Form(""), text: str = Form("")):
        key = f"written-{time.time_ns()}"
        try:
            raw = mailbox.write(name, address.strip(), mailbox.OUR_NAME, mailbox.US, subject, text,
                                mailbox.now_on(cases.today), f"{key}@practice.example")
        except (ValueError, IndexError):
            return mailbox_page(message="This email address cannot be used. Please check it.")
        cases.box.put_in(key, raw)
        cases.take_in_new()
        return mailbox_page(message="Your message was sent.")

    return app


def everything(folder, today=TODAY, model=None, more=None, plans=False):
    """The app with its real files. Its own data goes into the folder given. Only a test run gives `more`, the client files of another set
    of messages: its clients and contact details come on top of ours, and its history takes the place of ours."""
    folder.mkdir(parents=True, exist_ok=True)
    data, more = PROJECT / "data", more or {}
    clients = Clients(SHARED_CLIENTS, [data / "extra-clients.xlsx", *more.get("clients", [])], [data / "client-contacts.xlsx", *more.get("contacts", [])])
    database, rules = folder / "complaints.db", rule_lines(LIBRARY)
    history = History(more.get("history", data / "client-history.xlsx"), more.get("rates", data / "base-rates.xlsx"), today, charge_list(rules),
                      {i: c["Client type"] for i, c in clients.by_id.items()})
    cases = Cases(database, clients, mailbox.Mailbox(folder / "mailbox"), today, model or Reader(), Suggestions(history, rules), plans)
    people = accounts.staff_list(PROJECT / "data" / "complaints-staff.xlsx", SHARED_STAFF)
    tests = testing.Tests(database, PROJECT / "tests", PRACTICE, lambda place, day, more=None, plans=False: everything(place, day, model, more, plans)[0], lambda number: checks.run(
        number, lambda place, answers: everything(place, TODAY, answers), create_app, model or Reader(), PROJECT / "tests"))
    return cases, accounts.Accounts(database), people, history, tests


if __name__ == "__main__":
    import uvicorn

    # The app that a person starts lets the agent plan its steps, until the Complaints Manager chooses "Fixed steps". Tests start with the fixed steps
    uvicorn.run(create_app(*everything(PROJECT / "app-data", plans=True), crm_key=updates.take_key()), host="127.0.0.1", port=int(os.environ.get("FERNHAVEN_COMPLAINTS_PORT", 8002)))  # another port only for a second copy beside the first
