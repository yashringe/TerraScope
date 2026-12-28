"""Finding periods in what a user wrote. A date never comes from a language model."""

import re
from dataclasses import dataclass
from datetime import date, timedelta
from typing import TYPE_CHECKING

from terrascope.assistant.words import contains, fold
from terrascope.domain.periods import DatePeriod

if TYPE_CHECKING:
    from collections.abc import Callable

_MONTHS = (
    "jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|june?|july?|aug(?:ust)?|sep(?:t(?:ember)?)?"
    "|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?"
)
_NAMES = ("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec")
_NUMBERS = {
    "a": 1, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7,
    "eight": 8, "nine": 9, "ten": 10, "fifteen": 15, "twenty": 20, "thirty": 30,
}  # fmt: skip
_YEAR = r"(?:1[89]|20|21)\d\d(?!\d|\s*(?:m|mm|metres|meters|stations)\b)"
_TO = r"\s*(?:-|\u2013|\u2014|\bto\b|\buntil\b|\btill\b|\bthrough\b|\bup to\b|\bbis\b)\s*"
_TO_YEAR = rf"{_TO}(?:including\s+|the end of\s+)?"
_DAY = r"\d{4}-\d\d-\d\d"
_FROM = r"\b(?:since|from|starting in|starting from|seit)\s+"

MIN_REFERENCE_DAYS = 3652
"""Ten years. "Compared to 2015" names a year to compare with and no reference period."""

_REFERENCE = re.compile(
    r"(?:reference(?: period)?|normals?|baseline|compared (?:to|with)|relative to)"
    r"(?:\s+(?:of|from|is|period|the|normals?|baseline|reference))*\s*\W?\s*$",
    re.IGNORECASE,
)


@dataclass(frozen=True, slots=True)
class PeriodWords:
    """A period as the user wrote it, and what it means.

    ``problem`` says why it cannot be used. ``note`` names an assumption for the answer.
    ``is_reference`` marks years that only define what is normal.
    """

    text: str
    period: DatePeriod | None = None
    problem: str | None = None
    note: str | None = None
    is_reference: bool = False


def find_periods(message: str, today: date) -> list[PeriodWords]:
    """Return all periods in a message, in their order."""
    last_year = today.year - 1
    found: list[tuple[int, PeriodWords]] = []
    rest = message

    def years(match: re.Match[str]) -> PeriodWords:
        first, last = int(match["first"]), int(match["last"])
        return _between(match.group(), date(first, 1, 1), date(last + 1, 1, 1))

    def days(match: re.Match[str]) -> PeriodWords:
        try:
            first, last = date.fromisoformat(match["first"]), date.fromisoformat(match["last"])
        except ValueError:
            return PeriodWords(match.group(), problem="one of these dates does not exist")
        return _between(match.group(), first, last + timedelta(days=1))

    def months(match: re.Match[str]) -> PeriodWords:
        end_year = int(match["last_year"])
        year = int(match["first_year"] or end_year)
        return _between(
            match.group(),
            date(year, _month(match["first"]), 1),
            _after_month(end_year, _month(match["last"])),
        )

    def since(match: re.Match[str]) -> PeriodWords:
        month = _month(match["month"]) if match["month"] else 1
        start = date(int(match["first"]), month, 1)
        end = date(last_year + 1, 1, 1)
        if start >= end:
            return PeriodWords(match.group(), problem="this period has no complete year yet")
        note = f"I read “{match.group().strip()}” as until the end of {last_year}."
        return PeriodWords(match.group(), DatePeriod(start, end), note=note)

    def recent(match: re.Match[str]) -> PeriodWords:
        written = match["number"]
        number = int(written) if written and written.isdigit() else _NUMBERS.get(written or "a", 1)
        number *= 10 if match["unit"].lower().startswith("decade") else 1
        if not 1 <= number <= 200:
            return PeriodWords(match.group(), problem="this is not a usable number of years")
        first = last_year - number + 1
        note = f"I read “{match.group().strip()}” as {_span(first, last_year)}, in complete years."
        period = DatePeriod(date(first, 1, 1), date(last_year + 1, 1, 1))
        return PeriodWords(match.group(), period, note=note)

    def decade(match: re.Match[str]) -> PeriodWords:
        first = int(match["first"])
        return PeriodWords(match.group(), DatePeriod(date(first, 1, 1), date(first + 10, 1, 1)))

    def one_month(match: re.Match[str]) -> PeriodWords:
        year, month = int(match["year"]), _month(match["month"])
        return PeriodWords(
            match.group(), DatePeriod(date(year, month, 1), _after_month(year, month))
        )

    def season(match: re.Match[str]) -> PeriodWords:
        return PeriodWords(
            match.group(), problem="I cannot select single seasons, only whole months"
        )

    def open_start(match: re.Match[str]) -> PeriodWords:
        return PeriodWords(match.group(), problem="the first year is missing")

    def one_year(match: re.Match[str]) -> PeriodWords:
        year = int(match["first"])
        return PeriodWords(match.group(), DatePeriod(date(year, 1, 1), date(year + 1, 1, 1)))

    # The longer forms come first, and each match is blanked before the next form is tried.
    forms: tuple[tuple[str, Callable[[re.Match[str]], PeriodWords]], ...] = (
        (rf"(?P<first>{_DAY}){_TO}(?P<last>{_DAY})", days),
        (
            rf"\b(?P<first>{_MONTHS})\s*(?P<first_year>{_YEAR})?{_TO}"
            rf"(?P<last>{_MONTHS})\s+(?P<last_year>{_YEAR})",
            months,
        ),
        # Without "between", two years joined by "and" are two years and no period.
        (rf"\bbetween\s+(?P<first>{_YEAR})\s+and\s+(?P<last>{_YEAR})", years),
        (rf"\b(?P<first>{_YEAR}){_TO_YEAR}(?P<last>{_YEAR})", years),
        (
            rf"{_FROM}(?:(?P<month>{_MONTHS})\s+)?(?P<first>{_YEAR})"
            rf"(?:{_TO}(?:now|today|the present))?",
            since,
        ),
        (
            r"\b(?:last|past|previous)\s+(?:(?P<number>\d{1,3}|"
            + "|".join(_NUMBERS)
            + r")\s+)?(?P<unit>years?|decades?)\b",
            recent,
        ),
        (r"\b(?P<first>(?:18|19|20)\d0)s\b", decade),
        (rf"\b(?:spring|summer|autumn|fall|winter)s?\s+(?:of\s+|in\s+)?{_YEAR}", season),
        (rf"\b(?P<month>{_MONTHS})\s+(?:of\s+)?(?P<year>{_YEAR})", one_month),
        (rf"\b(?:until|till|before|up to)\s+{_YEAR}", open_start),
        (rf"\b(?P<first>{_YEAR})", one_year),
    )
    for pattern, read in forms:
        for match in re.finditer(pattern, rest, re.IGNORECASE):
            words = read(match)
            long = words.period is not None and words.period.days >= MIN_REFERENCE_DAYS
            if long and _REFERENCE.search(message[: match.start()]):
                words = PeriodWords(words.text, words.period, words.problem, None, True)
            found.append((match.start(), words))
        rest = re.sub(pattern, lambda m: " " * len(m.group()), rest, flags=re.IGNORECASE)
    return [words for _, words in sorted(found, key=lambda item: item[0])]


def select_period(words: str, periods: list[PeriodWords]) -> PeriodWords | None:
    """Return the period that the marked words belong to.

    A reader may mark only a part, such as "2015" in "2015 to 2025". The whole one is meant.
    """
    for period in periods:
        if contains(period.text, words) or contains(words, period.text):
            return period
    marked = set(re.findall(r"\d{4}", words))
    for period in periods:
        if marked & set(re.findall(r"\d{4}", period.text)):
            return period
    return None


def describe_period(period: DatePeriod) -> str:
    """Write a period as a person would."""
    last = period.end - timedelta(days=1)
    if (period.start.month, period.start.day, last.month, last.day) == (1, 1, 12, 31):
        return _span(period.start.year, last.year)
    if period.start.day == 1 and period.end.day == 1:
        months = f"{period.start:%B %Y}", f"{last:%B %Y}"
        return months[0] if months[0] == months[1] else " to ".join(months)
    return f"{period.start} to {last}"


def _span(first: int, last: int) -> str:
    return str(first) if first == last else f"{first} to {last}"


def _between(text: str, start: date, end: date) -> PeriodWords:
    if start >= end:
        return PeriodWords(text, problem="the end is before the start")
    return PeriodWords(text, DatePeriod(start, end))


def _month(name: str) -> int:
    return _NAMES.index(fold(name)[:3]) + 1


def _after_month(year: int, month: int) -> date:
    return date(year + 1, 1, 1) if month == 12 else date(year, month + 1, 1)
