"""Starts the same tests as the buttons on the Tests page, and writes the reports. Needs Ollama.

Start it in the project folder:
python code-tests/run_practice_test.py          the 30 practice messages, report in tests/practice-score.md
python code-tests/run_practice_test.py planned  the same 30, and the agent plans its steps, report in tests/planning/practice-score-agent-plans.md
python code-tests/run_practice_test.py final    another set, in the folder tests/final, report in tests/final-score.md
python code-tests/run_practice_test.py final planned   the same, and the agent plans its steps
   The report of another set names no words of the complaints. The full one stays in app-data, which never goes to GitHub.
python code-tests/run_practice_test.py checks   the 24 fixed checks, report in tests/checks-result.md
The result is also on the Tests page of the app.
"""
import sys
from pathlib import Path

PROJECT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT))

from app import checks, main, testing  # noqa: E402


def report(tests, run_id, full=True):
    run, rows = next(run for run in tests.runs() if run["id"] == run_id), tests.results(run_id)
    clean = lambda text: str(text or "").replace("|", "/").replace("\n", " ")
    title = "the 30 practice messages" if run["kind"] == testing.PRACTICE else f"{run['total']} messages: {run['kind']}"
    out = [f"# The score on {title}", "", f"Test {run_id}, started {run['started'].replace('T', ' ')}, finished "
           f"{(run['finished'] or 'not').replace('T', ' ')}. AI model: {run['model']}. {run['done']} of {run['total']} messages. {run['state']}.", "",
           "| Part | Kind | Right | Pass mark reached? |", "|---|---|---|---|"]
    out += [f"| {part} | {testing.KINDS[part][0]} | {passed} of {marked} | {'Yes' if reached else 'No'} |"
            for part, passed, marked, reached in testing.scores(rows)]
    out += ["", "| Mistake that may never happen | How many |", "|---|---|"]
    out += [f"| {what} | {len(found)}{': ' + ', '.join(found) if found else ''} |" for what, found in tests.never(rows)]
    asked = [r for r in rows if r["part"] == testing.QUESTIONS]
    if asked:
        marked = asked[0]["result"] != testing.NOT_MARKED
        wrong = [f"{r['message']} ({r['said']})" for r in asked if r["result"] == "Fail" or not marked and r["said"] != testing.NONE]
        named = f"{len(wrong)}{': ' + ', '.join(wrong) if wrong else ''}"
        out += ["", f"Messages with a question to the client that was not needed: {named}. The pass mark is at most 2." if marked else
                f"Messages with a question to the client: {named}. Not marked, because this set does not say which questions are right. The client always replied \"I don't know.\""]
    if not full:
        failed = [f"{r['message']}: {r['part']}" for r in rows if r["result"] == "Fail"]
        return "\n".join([*out, "", "Marked Fail: " + ("; ".join(failed) or "nothing") + "."]) + "\n"
    out += ["", tests.checks_in_short(), "", "## What was marked Fail", "",
            "| Message | Part | Expected | What the app said | Reason or the client's words |", "|---|---|---|---|---|"]
    out += [f"| {r['message']} | {r['part']} | {clean(r['expected'])} | {clean(r['said'])} | {clean(r['why'])} |" for r in rows if r["result"] == "Fail"]
    return "\n".join(out) + "\n"


def checks_report(tests, run_id):
    run, rows = next(run for run in tests.runs() if run["id"] == run_id), tests.results(run_id)
    clean = lambda text: str(text or "").replace("|", "/").replace("\n", " ")
    out = ["# The 24 fixed checks", "", f"Test {run_id}, started {run['started'].replace('T', ' ')}, finished {(run['finished'] or 'not').replace('T', ' ')}. "
           f"{run['state']}. {tests.checks_in_short()}", "", f'"{checks.GIVEN}": the answers of the AI model were given by the test. "{checks.MODEL}": {run["model"]} read and wrote.', "",
           "| Check | Situation | What must happen | What the app did | Result | Decided by |", "|---|---|---|---|---|---|"]
    return "\n".join(out + ["| " + " | ".join(clean(r[k]) for k in ("message", "part", "expected", "said", "result", "why")) + " |" for r in rows]) + "\n"


if __name__ == "__main__":
    tests = main.everything(PROJECT / "app-data")[-1]
    if sys.argv[1:] == ["checks"]:
        text = checks_report(tests, tests.start_checks(main.TODAY, wait=True))
        (PROJECT / "tests" / "checks-result.md").write_text(text, encoding="utf-8")
        sys.exit(print(text))
    name = sys.argv[1] if sys.argv[1:] else testing.PRACTICE
    if name == "planned":
        text = report(tests, tests.start(main.TODAY, testing.PLANNED, wait=True))
        (PROJECT / "tests" / "planning" / "practice-score-agent-plans.md").write_text(text, encoding="utf-8")
        sys.exit(print(text))
    run = tests.start(main.TODAY, name, wait=True, plans=sys.argv[2:] == ["planned"])
    if name != testing.PRACTICE:
        (PROJECT / "app-data" / f"{name}-score-full.md").write_text(report(tests, run), encoding="utf-8")
    text = report(tests, run, full=name == testing.PRACTICE)
    (PROJECT / "tests" / ("practice-score.md" if name == testing.PRACTICE else f"{name}-score.md")).write_text(text, encoding="utf-8")
    print(text)
