"""Working days and the deadlines of a complaint. The numbers are in rules.json."""
import json
from datetime import date, timedelta
from pathlib import Path

SOURCES = json.loads((Path(__file__).resolve().parent.parent / "rules.json").read_text(encoding="utf-8"))
RULES = {name: rule["value"] for name, rule in SOURCES.items()}
HOLIDAYS = {date.fromisoformat(day) for day in RULES["bank_holidays_england"]}
YEARS = {day.year for day in HOLIDAYS}


def is_working_day(day):
    if day.year not in YEARS:
        raise ValueError(f"rules.json has no bank holidays for {day.year}")
    return day.weekday() < 5 and day not in HOLIDAYS


def add_working_days(day, count):
    """The day a number of working days later. The first day is day 0, even on a weekend."""
    while count:
        day += timedelta(1)
        count -= is_working_day(day)
    return day


def working_days_used(start, end):
    """The first day is day 0, so from Wednesday to the next Monday is 3 working days."""
    return sum(is_working_day(start + timedelta(n)) for n in range(1, (end - start).days + 1))


def on_or_before(day):
    """The day itself, or the last working day before it."""
    while not is_working_day(day):
        day -= timedelta(1)
    return day


def keep_until(closed):
    """The day until which the file of a closed complaint is kept. A file closed on 29 February is kept until 1 March."""
    year = closed.year + RULES["keep_complaint_files_years"]
    try:
        return closed.replace(year=year)
    except ValueError:
        return date(year, 3, 1)


def deadlines(arrived):
    eight_weeks = arrived + timedelta(RULES["final_response_days"])
    return {"acknowledge_by": add_working_days(arrived, RULES["acknowledge_working_days"]),
            "short_letter_by": add_working_days(arrived, RULES["short_letter_working_days"]),
            "update_by": next_update(arrived),
            "eight_weeks": eight_weeks,
            "final_response_by": on_or_before(eight_weeks)}


def next_update(day):
    """The client hears from us again within 2 weeks of this day."""
    return on_or_before(day + timedelta(RULES["client_update_days"]))


def in_words(day):
    return f"{day.day} {day:%B %Y}"
