"""Checking what a language model wrote, before anyone reads it."""

import re
from collections.abc import Mapping, Sequence

from terrascope.assistant.facts import Fact

MAX_SUMMARY = 900

_PLACEHOLDER = re.compile(r"\{([a-z0-9_.]+)\}")
_FIXED = re.compile(r"\b95\s?% (?:confidence )?(?:interval|range)|\bat least 1 mm\b")
"""Phrases whose numbers belong to the method and never change."""

_NUMBER = re.compile(r"\d[\d.,]*")
_NUMBER_WORDS = re.compile(
    r"\b(two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|thirteen|fourteen|fifteen"
    r"|sixteen|seventeen|eighteen|nineteen|twenty|thirty|forty|fifty|sixty|seventy|eighty|ninety"
    r"|hundreds?|thousands?|half|halved|doubled?|twice|tripled?|percent)\b",
    re.IGNORECASE,
)
_FORBIDDEN = {
    r"climate (?:trend|change)|global warming": "it speaks of the climate",
    r"\bcaus|because|due to|driven by|\bprov(?:e|es|en|ing)\b": "it claims a cause or a proof",
    r"\bsignifican|\bdefinite|\bcertain|undoubted|\bclearly": "it sounds more certain than it is",
    r"https?:|www\.|[<>`]|\[": "it contains a link or markup",
    r"\bwill\b|\bforecast|\bpredict|in the future": "it speaks about the future",
}
_RISE = re.compile(
    r"\b(rose|risen|rises?|rising|increas\w*|warmer|warmed|warming|wetter|gain\w*|grew|higher)\b",
    re.IGNORECASE,
)
_FALL = re.compile(
    r"\b(fell|fallen|falls?|falling|decreas\w*|declin\w*|cooler|cooled|cooling|colder|drier"
    r"|dropp?\w*|lower|shrank|less)\b",
    re.IGNORECASE,
)

_UNCERTAIN = re.compile(
    r"uncertain|unclear|not clear|includ\w* zero|\{[a-z0-9_.]*(?:interval|clarity)\}", re.IGNORECASE
)
"""Words for an uncertain result, or a fact that shows how uncertain it is."""


def find_faults(text: str, facts: Mapping[str, Fact], allowed: Sequence[str]) -> list[str]:
    """Return why a summary cannot be shown. An empty list means that it can.

    Args:
        text: The summary with placeholders such as ``{change}``.
        facts: The statements that the placeholders stand for.
        allowed: Texts whose numbers may be repeated, such as the question.
    """
    faults = []
    if len(text) > MAX_SUMMARY:
        faults.append(f"it is longer than {MAX_SUMMARY} characters")
    used = _PLACEHOLDER.findall(text)
    if not used:
        faults.append("it uses no placeholder")
    unknown = sorted(set(used) - set(facts))
    if unknown:
        faults.append(f"it uses unknown placeholders: {', '.join(unknown)}")
    rest = _FIXED.sub(" ", _PLACEHOLDER.sub(" ", text))
    if "{" in rest or "}" in rest:
        faults.append("it contains a damaged placeholder")
    invented = sorted(numbers_in([rest]) - numbers_in(allowed))
    if invented:
        faults.append(f"it contains numbers of its own: {', '.join(invented)}")
    if words := _NUMBER_WORDS.findall(rest):
        faults.append(f"it contains number words: {', '.join(sorted(set(words)))}")
    for pattern, why in _FORBIDDEN.items():
        if match := re.search(pattern, rest, re.IGNORECASE):
            faults.append(f"{why} (“{match.group()}”)")
    if any(facts[key].uncertain for key in used if key in facts):
        if not _UNCERTAIN.search(text):
            faults.append("it does not say that the result is uncertain")
        if re.search(r"not include zero|exclud\w* zero", text, re.IGNORECASE):
            faults.append("the interval does include zero")
    faults += _find_wrong_directions(text, facts)
    return faults


def mark_values(text: str, facts: Mapping[str, Fact]) -> str:
    """Turn values that a model copied exactly from the facts into their placeholders.

    Anything that differs from the fact in a single character stays, and is found as a fault.
    """
    for key, fact in sorted(facts.items(), key=lambda item: -len(item[1].text)):
        # Not inside a longer number, such as 1.5 in 11.5 or in 1.52.
        pattern = rf"(?<![\w.,+\-−]){re.escape(fact.text)}(?![\w%]|[.,]\d)"  # noqa: RUF001
        text = re.sub(pattern, "{" + key + "}", text)
    return text


def _find_wrong_directions(text: str, facts: Mapping[str, Fact]) -> list[str]:
    """Find sentences that call a rise a fall, or the other way round.

    A sentence with words for both directions cannot be judged this way, so it is refused.
    """
    faults = []
    for sentence in re.split(r"(?<=[.!?;])\s+", text):
        keys = _PLACEHOLDER.findall(sentence)
        directions = {facts[key].direction for key in keys if key in facts} - {None}
        if not directions:
            continue
        rise, fall = bool(_RISE.search(sentence)), bool(_FALL.search(sentence))
        if (rise and directions != {1}) or (fall and directions != {-1}):
            faults.append(f"a word for the direction does not fit in “{sentence.strip()}”")
    return faults


def fill(text: str, facts: Mapping[str, Fact]) -> str:
    """Put the values into a checked summary.

    "Fell by" already says the direction, so "fell by −2 °C" would say it twice.
    """  # noqa: RUF002

    def write(match: re.Match[str]) -> str:
        value = facts[match[1]].text
        before = text[: match.start()].split()[-2:]
        directed = before[-1:] == ["by"] and (_RISE.search(before[0]) or _FALL.search(before[0]))
        return value.lstrip("+−") if directed else value  # noqa: RUF001

    filled = _PLACEHOLDER.sub(write, text).strip()
    # The values bring their units, and the sentence may repeat them.
    return re.sub(r"\b(per year|per decade|days) \1\b", r"\1", filled)


def numbers_in(texts: Sequence[str]) -> set[str]:
    """Return all numbers in some texts, without the punctuation after them."""
    return {number.rstrip(".,") for text in texts for number in _NUMBER.findall(text)}
