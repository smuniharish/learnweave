"""Deterministic check that reworded claims preserve the facts of the original.

Model wording is accepted only when it keeps every fact of the claim it
rewrites. Both texts are reduced to normalised facts that are compared as
multisets, so a repeated number must stay repeated and an added one is
detected:

* quantities: numbers with their sign, scale words (``2k``, ``3 million``),
  currencies, units and percentages; number words up to ninety are read as
  digits, so ``thirteen`` matches ``13``;
* ranges (``10-20 ms``, ``between 10 and 20 ms``), dates and times of day;
* rate denominators (``5/min``, ``5 req/s``) and letter-and-number labels
  such as ``p99`` or ``v2``;
* negations and bounds (``at least``, ``at most``), which must keep their
  counts;
* hedges and association wording, which must not be dropped;
* certainty boosters and causal wording, which must not be added;
* condition markers, which must not be dropped, and condition values the
  original mentions, which must still be mentioned.

The check is lexical and deliberately conservative: it rejects some valid
paraphrases (for example ``failed`` for ``did not succeed``) rather than
accept a changed fact. It does not understand meaning, so new entity
names, reordered steps or changed comparisons without marker words are not
detected; claims stay subject to review regardless of their wording.
"""

from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass
from decimal import Decimal
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable

# List markers such as "1) " are formatting, not facts; rewording may drop them.
_LIST_MARKER = re.compile(r"(?<![^\s:;,])\d{1,2}\)(?=\s)")
_MONTHS = {
    name: index
    for index, names in enumerate(
        (
            ("jan", "january"),
            ("feb", "february"),
            ("mar", "march"),
            ("apr", "april"),
            ("may",),
            ("jun", "june"),
            ("jul", "july"),
            ("aug", "august"),
            ("sep", "sept", "september"),
            ("oct", "october"),
            ("nov", "november"),
            ("dec", "december"),
        ),
        start=1,
    )
    for name in names
}
_MONTH = "|".join(sorted(_MONTHS, key=len, reverse=True))
_ISO_DATE = re.compile(r"\b(\d{4})-(\d{2})-(\d{2})(?:[T ](\d{2}):(\d{2})(?::\d{2})?Z?)?\b")
_DAY_MONTH = re.compile(rf"\b(\d{{1,2}})(?:st|nd|rd|th)?\s+({_MONTH})\.?,?\s+(\d{{4}})\b", re.I)
_MONTH_DAY = re.compile(rf"\b({_MONTH})\.?\s+(\d{{1,2}})(?:st|nd|rd|th)?,?\s+(\d{{4}})\b", re.I)
_MONTH_YEAR = re.compile(rf"\b({_MONTH})\.?\s+(\d{{4}})\b", re.I)
_TIME = re.compile(r"\b(\d{1,2}):(\d{2})(?::\d{2})?\b")
_WORDS = {
    "zero": 0,
    "two": 2,
    "three": 3,
    "four": 4,
    "five": 5,
    "six": 6,
    "seven": 7,
    "eight": 8,
    "nine": 9,
    "ten": 10,
    "eleven": 11,
    "twelve": 12,
    "thirteen": 13,
    "fourteen": 14,
    "fifteen": 15,
    "sixteen": 16,
    "seventeen": 17,
    "eighteen": 18,
    "nineteen": 19,
    "twenty": 20,
    "thirty": 30,
    "forty": 40,
    "fifty": 50,
    "sixty": 60,
    "seventy": 70,
    "eighty": 80,
    "ninety": 90,
}
# "one" is left out: it is far more often a pronoun than a count.
_WORD = re.compile(rf"\b({'|'.join(_WORDS)})\b", re.I)
_TWICE = re.compile(r"\btwice\b", re.I)
_CURRENCY_SYMBOLS = {"$": "USD", "€": "EUR", "£": "GBP", "¥": "JPY", "₹": "INR"}
_CODES = "USD|EUR|GBP|JPY|INR|CHF|CAD|AUD"
_UNITS = {
    unit: canonical
    for canonical, units in {
        "%": ("%", "percent", "pct"),
        "ms": ("ms", "msec", "millisecond", "milliseconds"),
        "s": ("s", "sec", "secs", "second", "seconds"),
        "min": ("min", "mins", "minute", "minutes"),
        "h": ("h", "hr", "hrs", "hour", "hours"),
        "d": ("day", "days"),
        "wk": ("wk", "wks", "week", "weeks"),
        "mo": ("month", "months"),
        "y": ("yr", "yrs", "year", "years"),
        "x": ("x", "times", "fold"),
        "b": ("byte", "bytes"),
        "kb": ("kb",),
        "mb": ("mb",),
        "gb": ("gb",),
        "tb": ("tb",),
        "mg": ("mg",),
        "g": ("g", "gram", "grams"),
        "kg": ("kg", "kilogram", "kilograms"),
        "mm": ("mm", "millimetre", "millimetres", "millimeter", "millimeters"),
        "cm": ("cm",),
        "m": ("m", "metre", "metres", "meter", "meters"),
        "km": ("km", "kilometre", "kilometres", "kilometer", "kilometers"),
        "km/h": ("km/h", "kph"),
        "mph": ("mph",),
        "ml": ("ml",),
        "l": ("l", "litre", "litres", "liter", "liters"),
        "hz": ("hz",),
        "khz": ("khz",),
        "mhz": ("mhz",),
        "ghz": ("ghz",),
        "w": ("w", "watt", "watts"),
        "kw": ("kw",),
        "kwh": ("kwh",),
        "v": ("v", "volt", "volts"),
        "a": ("amp", "amps"),
        "psi": ("psi",),
        "pa": ("pa",),
        "kpa": ("kpa",),
        "mpa": ("mpa",),
        "bar": ("bar",),
        "n": ("newton", "newtons"),
        "rpm": ("rpm",),
    }.items()
    for unit in units
}
_UNIT = "|".join(re.escape(unit) for unit in sorted(_UNITS, key=len, reverse=True))
_QUANTITY = re.compile(
    rf"""
    (?<![\w.])(?<![A-Za-z][-/])
    (?P<prefix>[$€£¥₹]|(?:{_CODES})\s?)?
    (?P<sign>[-\u2212+](?=\d|\.\d))?
    (?P<number>\d{{1,3}}(?:,\d{{3}})+(?:\.\d+)?|\d+(?:\.\d+)?|\.\d+)
    (?P<scale>\s?(?:k|K|M|bn)\b|\s(?:thousand|million|billion)\b)?
    (?P<unit>\s?%|\s?°\s?[CFcf]\b|\s?(?i:{_UNIT})(?![\w/]))?
    (?P<suffix>\s(?:{_CODES})\b)?
    """,
    re.X,
)
_SCALES = {
    "k": 1_000,
    "thousand": 1_000,
    "m": 1_000_000,
    "million": 1_000_000,
    "bn": 1_000_000_000,
    "billion": 1_000_000_000,
}
_RANGE_JOIN = re.compile(r"^(?:-|\u2013|\u2014|\s*(?:\u2013|\u2014|to)\s*)$")
_RANGE_AND = re.compile(r"^\s+and\s+$")
_BETWEEN = re.compile(r"\bbetween\s+$", re.I)


def _words(*phrases: str) -> re.Pattern[str]:
    return re.compile(r"\b(?:" + "|".join(phrases) + r")\b", re.I)


_NEGATION = re.compile(r"\b(?:not|no|never|none|neither|nor|without|cannot)\b|n't\b", re.I)
_HEDGES = _words(
    "may",
    "might",
    "could",
    "possibly",
    "perhaps",
    "likely",
    "probably",
    "suggests?",
    "appears?",
    "seems?",
    "typically",
    "usually",
    "often",
    "generally",
    "tends?",
    "about",
    "approximately",
    "around",
    "roughly",
    "nearly",
    "estimated",
)
# Bounds are facts, not hedges: "at least 3" and "at most 3" differ.
_LOWER_BOUNDS = _words("at least", "minimum", "or more", "or greater")
_UPPER_BOUNDS = _words("at most", "up to", "maximum", "or fewer", "or less")
# Letter-and-number labels such as p99, v2 or S3 identify what is measured.
_LABEL = re.compile(r"\b([A-Za-z]+\d+(?:\.\d+)?)(?![\w.])")
# The denominator of a rate (5/min, 5 req/s) is part of its unit.
_RATE = re.compile(r"\d[\w%]*\s?(?:[A-Za-z]+)?/([A-Za-z]+)\b")
_ASSOCIATION = _words("associat\\w*", "correlat\\w*", "linked")
_BOOSTERS = _words(
    "always",
    "definitely",
    "certainly",
    "guarantee[sd]?",
    "proven",
    "proves?",
    "ensures?",
    "must",
    "invariably",
    "conclusively",
    "undoubtedly",
    "clearly",
    "all",
    "every",
)
_CAUSAL = _words(
    "because",
    "caus\\w*",
    "due to",
    "leads? to",
    "led to",
    "results? in",
    "resulted in",
    "resulting in",
    "therefore",
    "thus",
    "hence",
    "consequently",
    "as a result",
    "drives?",
    "driven by",
    "triggers?",
    "triggered",
    "fix(?:es|ed)?",
    "prevents?",
    "prevented",
)
_CONDITIONS = _words("if", "when", "whenever", "where", "provided", "given")
_EXCLUSIVE = _words("only", "unless", "except")


@dataclass(frozen=True, slots=True)
class ClaimFacts:
    """Normalised facts of a claim.

    Attributes:
        quantities: Quantities, ranges, dates and times as normalised tokens.
        negations: Number of negations.
        hedges: Number of hedging words.
        lower_bounds: Number of lower-bound phrases such as ``at least``.
        upper_bounds: Number of upper-bound phrases such as ``at most``.
        associations: Number of association words.
        boosters: Number of certainty boosters.
        causal: Number of causal phrases.
        conditions: Number of condition markers.
        exclusive: Number of exclusivity markers such as ``only``.
    """

    quantities: Counter[str]
    negations: int
    hedges: int
    lower_bounds: int
    upper_bounds: int
    associations: int
    boosters: int
    causal: int
    conditions: int
    exclusive: int


def extract_facts(text: str) -> ClaimFacts:
    """Return the normalised facts of ``text``."""
    quantities: Counter[str] = Counter()
    text = _LIST_MARKER.sub(" ", text)
    text = _TWICE.sub("2 times", text)
    text = _WORD.sub(lambda match: str(_WORDS[match.group(1).lower()]), text)
    text = _collect(_ISO_DATE, text, quantities, _iso_date)
    text = _collect(_DAY_MONTH, text, quantities, lambda m: _date(m[3], m[2], m[1]))
    text = _collect(_MONTH_DAY, text, quantities, lambda m: _date(m[3], m[1], m[2]))
    text = _collect(_MONTH_YEAR, text, quantities, lambda m: _date(m[2], m[1]))
    text = _collect(_TIME, text, quantities, lambda m: f"time:{int(m[1]):02d}:{m[2]}")
    text = _collect(_LABEL, text, quantities, lambda m: f"label:{m[1].lower()}")
    quantities.update(
        f"per:{_UNITS.get(unit.lower(), unit.lower())}" for unit in _RATE.findall(text)
    )
    quantities.update(_quantities(text))
    return ClaimFacts(
        quantities=quantities,
        negations=len(_NEGATION.findall(text)),
        hedges=len(_HEDGES.findall(text)),
        lower_bounds=len(_LOWER_BOUNDS.findall(text)),
        upper_bounds=len(_UPPER_BOUNDS.findall(text)),
        associations=len(_ASSOCIATION.findall(text)),
        boosters=len(_BOOSTERS.findall(text)),
        causal=len(_CAUSAL.findall(text)),
        conditions=len(_CONDITIONS.findall(text)),
        exclusive=len(_EXCLUSIVE.findall(text)),
    )


def claim_discrepancies(
    original: str, candidate: str, *, mentioned: Iterable[str] = ()
) -> tuple[str, ...]:
    """Return why ``candidate`` does not preserve the facts of ``original``.

    Args:
        original: Claim whose facts are authoritative.
        candidate: Proposed rewording.
        mentioned: Values, such as condition values, that the candidate must
            still mention when the original mentions them.

    Returns:
        Human-readable discrepancies; empty when the wording is acceptable.
    """
    source, reworded = extract_facts(original), extract_facts(candidate)
    problems: list[str] = []
    added = reworded.quantities - source.quantities
    removed = source.quantities - reworded.quantities
    if added:
        problems.append(f"added or changed quantities: {_listed(added)}")
    if removed:
        problems.append(f"dropped or changed quantities: {_listed(removed)}")
    if reworded.negations != source.negations:
        problems.append("changed negation")
    if reworded.hedges < source.hedges:
        problems.append("dropped hedging or uncertainty")
    if (reworded.lower_bounds, reworded.upper_bounds) != (source.lower_bounds, source.upper_bounds):
        problems.append("changed bounds")
    if reworded.associations < source.associations:
        problems.append("dropped association wording")
    if reworded.boosters > source.boosters:
        problems.append("increased certainty")
    if reworded.causal > source.causal:
        problems.append("added causal wording")
    if reworded.conditions < source.conditions or reworded.exclusive < source.exclusive:
        problems.append("dropped conditions")
    lowered_original, lowered_candidate = original.lower(), candidate.lower()
    missing = sorted(
        value
        for value in {item.strip().lower() for item in mentioned}
        if value and value in lowered_original and value not in lowered_candidate
    )
    if missing:
        problems.append(f"dropped condition values: {', '.join(missing)}")
    return tuple(problems)


def _collect(
    pattern: re.Pattern[str],
    text: str,
    into: Counter[str],
    token: Callable[[re.Match[str]], str],
) -> str:
    def replace(match: re.Match[str]) -> str:
        into[token(match)] += 1
        return " "

    return pattern.sub(replace, text)


def _iso_date(match: re.Match[str]) -> str:
    date = f"date:{match[1]}-{match[2]}-{match[3]}"
    return date if match[4] is None else f"{date}T{match[4]}:{match[5]}"


def _date(year: str, month: str, day: str | None = None) -> str:
    number = _MONTHS[month.lower().rstrip(".")]
    if day is None:
        return f"date:{year}-{number:02d}"
    return f"date:{year}-{number:02d}-{int(day):02d}"


def _quantities(text: str) -> list[str]:
    found = [(match, _value(match), _unit(match)) for match in _QUANTITY.finditer(text)]
    tokens: list[str] = []
    index = 0
    while index < len(found):
        match, value, unit = found[index]
        if index + 1 < len(found):
            following, end, end_unit = found[index + 1]
            gap = text[match.end() : following.start()]
            joined = _RANGE_JOIN.match(gap) or (
                _RANGE_AND.match(gap) and _BETWEEN.search(text[: match.start()])
            )
            if joined and (not unit or not end_unit or unit == end_unit):
                shared = unit or end_unit
                tokens.append(f"range:{value}{shared}..{end}{shared}")
                index += 2
                continue
        tokens.append(f"{value}{unit}")
        index += 1
    return tokens


def _value(match: re.Match[str]) -> str:
    number = Decimal(match["number"].replace(",", ""))
    scale = (match["scale"] or "").strip().lower()
    if scale:
        number *= _SCALES[scale]
    if match["sign"] in {"-", "\u2212"}:
        number = -number
    currency = _currency(match["prefix"]) or _currency(match["suffix"])
    text = format(number.normalize(), "f")
    return f"{currency}{text}" if currency else text


def _currency(text: str | None) -> str:
    if not text:
        return ""
    code = text.strip()
    return _CURRENCY_SYMBOLS.get(code, code.upper()) + " "


def _unit(match: re.Match[str]) -> str:
    raw = (match["unit"] or "").strip().replace(" ", "").lower()
    return raw if raw.startswith("°") else _UNITS.get(raw, "")


def _listed(counter: Counter[str]) -> str:
    return ", ".join(
        f"{token} x{count}" if count > 1 else token for token, count in sorted(counter.items())
    )
