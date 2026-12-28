"""Finding words, places and names of variables in what a user wrote."""

import re
import unicodedata
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from enum import StrEnum

from terrascope.assistant.proposal import Quantity
from terrascope.domain.geography import Point

_UMLAUTS = str.maketrans({"ä": "ae", "ö": "oe", "ü": "ue", "ß": "ss"})

VARIABLE_WORDS = {
    Quantity.TEMPERATURE: re.compile(
        r"temperat|warm|\bheat|\bhot|\bcold|\bcool|\bchill|\bmild|\bwaerm|\bkalt|\bkaelt|\bheiss"
    ),
    Quantity.PRECIPITATION: re.compile(
        r"precipit|\brain|\bwet|\bdry|\bdrie|\bdrought|\bniederschl|\bregen|\bnass|\btrocken"
    ),
}
"""A variable needs one of these words. A reader that names it without them is not believed."""

_COUNTRY = {"germany", "german", "deutschland", "all of germany", "the whole of germany"}
_PART_OF_COUNTRY = re.compile(
    r"\b(north|south|east|west|central|northern|southern|eastern|western|coastal|alpine"
    r"|northeastern|northwestern|southeastern|southwestern) germany\b"
)
_STATES = {
    "Baden-Württemberg": (),
    "Bayern": ("bavaria",),
    "Berlin": (),
    "Brandenburg": (),
    "Bremen": (),
    "Hamburg": (),
    "Hessen": ("hesse",),
    "Mecklenburg-Vorpommern": ("mecklenburg western pomerania",),
    "Niedersachsen": ("lower saxony",),
    "Nordrhein-Westfalen": ("north rhine westphalia", "nrw"),
    "Rheinland-Pfalz": ("rhineland palatinate",),
    "Saarland": (),
    "Sachsen": ("saxony",),
    "Sachsen-Anhalt": ("saxony anhalt",),
    "Schleswig-Holstein": (),
    "Thüringen": ("thuringia",),
}
_CITIES = {
    "munich": "muenchen",
    "cologne": "koeln",
    "nuremberg": "nuernberg",
    "hanover": "hannover",
}
_FILLERS = re.compile(r"^(in|at|near|for|the|station|weather station|city of|state of) ")

_YES = {"yes", "y", "yeah", "yep", "ok", "okay", "sure", "please do", "go ahead", "ja", "do it"}
_NO = {"no", "n", "nope", "nein", "no thanks", "dont", "do not"}


def fold(text: str) -> str:
    """Reduce text to lower-case letters and digits, separated by single spaces."""
    plain = unicodedata.normalize("NFC", text).casefold().translate(_UMLAUTS)
    plain = "".join(c for c in unicodedata.normalize("NFKD", plain) if not unicodedata.combining(c))
    return " ".join(re.findall(r"[a-z0-9]+", plain.replace("'", "")))


def contains(text: str, words: str) -> bool:
    """Whether the words are in the text, whatever their case and punctuation."""
    wanted = fold(words)
    return bool(wanted) and f" {wanted} " in f" {fold(text)} "


def contains_each(text: str, words: str) -> bool:
    """Whether every single word is in the text, such as "has changed" in "has it changed"."""
    wanted = set(fold(words).split())
    return bool(wanted) and wanted <= set(fold(text).split())


def names_variable(words: str, quantity: Quantity) -> bool:
    """Whether the words can mean this variable, and not only the other one."""
    pattern = VARIABLE_WORDS.get(quantity)
    return pattern is not None and pattern.search(fold(words)) is not None


def is_yes(text: str) -> bool:
    """Whether a reply is nothing but an agreement."""
    folded = fold(text)
    return folded in _YES or folded.removesuffix(" please") in _YES


def is_no(text: str) -> bool:
    """Whether a reply is nothing but a refusal."""
    return fold(text) in _NO


class PlaceKind(StrEnum):
    """What kind of place a name stands for."""

    COUNTRY = "country"
    PART = "part"
    STATE = "state"
    STATION = "station"
    UNKNOWN = "unknown"


@dataclass(frozen=True, slots=True)
class StationInfo:
    """A station that the installation knows."""

    location_id: str
    name: str
    state: str
    point: Point


@dataclass(frozen=True, slots=True)
class Place:
    """What a name can mean. Several stations mean that it is ambiguous."""

    kind: PlaceKind
    name: str
    stations: tuple[StationInfo, ...] = ()


def find_place(words: str, message: str, stations: Sequence[StationInfo]) -> Place:
    """Look up a place.

    Args:
        words: The words that name it.
        message: The message that contains them, because the word before can change the meaning.
        stations: All known stations.
    """
    name = fold(words)
    while (shorter := _FILLERS.sub("", name)) != name:
        name = shorter
    for part in _PART_OF_COUNTRY.finditer(fold(message)):
        if name in part.group() or part.group() in name:
            return Place(PlaceKind.PART, part.group().title())
    if name in _COUNTRY:
        return Place(PlaceKind.COUNTRY, "Germany")
    found = _find_stations(_CITIES.get(name, name), stations)
    for state, others in _STATES.items():
        if name == fold(state) or name in others:
            # Berlin, Hamburg and Bremen are cities as well, and a city means its stations.
            city = name in ("berlin", "hamburg", "bremen")
            if not (city and found):
                inside = tuple(s for s in stations if fold(s.state) == fold(state))
                return Place(PlaceKind.STATE, state, inside)
    if found:
        return Place(PlaceKind.STATION, words, found)
    return Place(PlaceKind.UNKNOWN, words)


def _find_stations(name: str, stations: Iterable[StationInfo]) -> tuple[StationInfo, ...]:
    matches = []
    for station in stations:
        known = fold(station.name)
        if name in (known, station.location_id):
            return (station,)
        if f" {name} " in f" {known} ":
            matches.append(station)
    return tuple(matches)


def find_known_places(message: str, stations: Sequence[StationInfo]) -> list[str]:
    """Find the names of places in a message without the help of a language model."""
    folded = f" {fold(message)} "
    names = [*_COUNTRY, *_CITIES]
    names += [name for state, others in _STATES.items() for name in (fold(state), *others)]
    for station in stations:
        names += [station.location_id, fold(station.name)]
        first, *others = fold(station.name).split()
        # Short words such as "Main" in "Frankfurt/Main" have other meanings.
        names += [first, *(word for word in others if len(word) >= 5)]
    found: list[tuple[int, str]] = []
    for name in sorted(set(names), key=len, reverse=True):
        position = folded.find(f" {name} ")
        if position >= 0:
            found.append((position, name))
            # A longer name such as Saxony-Anhalt must not be found again as Saxony.
            folded = folded.replace(f" {name} ", f" {'#' * len(name)} ")
    return [name for _, name in sorted(found)]
