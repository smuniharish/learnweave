"""Deterministic check that reworded claims preserve the facts of the original.

Model wording is accepted only when it keeps every fact of the claim it
rewrites. Both texts are reduced to normalised facts and compared:

* quantities, compared as multisets so a repeated value must stay repeated:
  integers, decimals, scientific notation (``1.2e-3``, ``3 x 10^6``), signs,
  scale words (``2k``, ``3 million``), number words (``one hundred and
  twenty-five``), currencies, ranges (``10-20 ms``, ``between 10 and 20``),
  ratios, dates and times of day. Units are part of the quantity: SI symbols
  are case-sensitive (``mW`` is not ``MW``), unit names map to their symbols
  (``10 milliseconds`` is ``10ms``), ``%``, percentage points, basis points
  and ``ppm``/``ppb`` stay distinct, and unknown units are kept verbatim.
  Written precision is kept, so ``5.0`` is not ``5``;
* identifiers such as ``error_code``, ``p99``, ``v1.2.3``, ``HTTP/2`` or
  ``OpenAI``, and capitalised names inside a sentence;
* marker words, whose counts must match: negation, bounds (``at least``),
  hedges, certainty boosters, alternatives (``or``), direction
  (``increase``/``decrease``), polarity (``better``/``worse``) and outcome
  (``succeeded``/``failed``). Conditions and exclusivity (``if``, ``only``)
  and association wording must not be dropped, and causal wording must not be
  added;
* relations: what is compared (``A faster than B``), ordered (``A before
  B``) or causally linked, so swapping the two sides is detected;
* vocabulary: every content word of the candidate must come from the
  original and every content word of the original must be kept, apart from
  function words and a few template words such as ``perform`` or
  ``procedure``;
* condition values the original mentions, which must still be mentioned;
* invisible or control characters, which are never accepted.

The check is lexical and deliberately conservative: it rejects many valid
paraphrases rather than accept a changed fact, and it cannot establish that
two sentences mean the same thing. Callers keep the original claim whenever
any discrepancy is reported, and claims stay subject to review regardless of
their wording.
"""

from __future__ import annotations

import re
import unicodedata
from collections import Counter
from dataclasses import dataclass
from decimal import Decimal, localcontext
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Mapping

# Extracted facts are replaced by private-use placeholders so later passes skip them.
_PRIVATE = re.compile("[\ue000-\uf8ff]")
_SLOT_OPEN, _SLOT_CLOSE, _SLOT_DIGIT = "\ue000", "\ue00b", 0xE001
_TOKEN = re.compile(r"\ue000([\ue001-\ue00a]+)\ue00b|([.,;:!?])|[^\W\d_]+(?:['\u2019-][^\W\d_]+)*")
_HIDDEN = frozenset({"Cc", "Cf", "Co", "Cs", "Cn"})

_SUPERSCRIPTS = str.maketrans(
    "\u2070\u00b9\u00b2\u00b3\u2074\u2075\u2076\u2077\u2078\u2079\u207a\u207b", "0123456789+-"
)
_SUPERSCRIPT = re.compile("[\u207a\u207b]?[\u2070\u00b9\u00b2\u00b3\u2074-\u2079]+")
_REWRITES: tuple[tuple[re.Pattern[str], str], ...] = tuple(
    (re.compile(pattern, re.I), replacement)
    for pattern, replacement in (
        # List markers such as "1) " are formatting, not facts.
        (r"(?<![^\s:;,])\d{1,2}\)(?=\s)", " "),
        (r"->|=>|\u2192|\u21d2", " then "),
        (r"<=|\u2264|\u2a7d", " at most "),
        (r">=|\u2265|\u2a7e", " at least "),
        (r"!=|\u2260", " not equal to "),
        (r"<", " less than "),
        (r">", " more than "),
        (r"\u2248|~(?=\s?\d)", " approximately "),
        (r"\u00b1|\+/-", " plus-minus "),
        (r"\bwon['\u2019]t\b", "will not"),
        (r"\bcan['\u2019]t\b", "can not"),
        (r"\bshan['\u2019]t\b", "shall not"),
        (r"\b(\w+)n['\u2019]t\b", r"\1 not"),
        (r"\btwice\b", "2 times"),
        (r"\bthrice\b", "3 times"),
    )
)

_SMALL = {
    word: value
    for value, word in enumerate(
        [
            "zero",
            "one",
            "two",
            "three",
            "four",
            "five",
            "six",
            "seven",
            "eight",
            "nine",
            "ten",
            "eleven",
            "twelve",
            "thirteen",
            "fourteen",
            "fifteen",
            "sixteen",
            "seventeen",
            "eighteen",
            "nineteen",
        ]
    )
} | {
    word: 20 + 10 * index
    for index, word in enumerate(
        ["twenty", "thirty", "forty", "fifty", "sixty", "seventy", "eighty", "ninety"]
    )
}
_MAGNITUDES = {
    "hundred": 100,
    "thousand": 10**3,
    "million": 10**6,
    "billion": 10**9,
    "trillion": 10**12,
}
_NUMBER_WORD = "|".join(sorted([*_SMALL, *_MAGNITUDES], key=len, reverse=True))
_MAGNITUDE_WORD = "|".join(_MAGNITUDES)
# "a hundred" reads as one hundred; a lone article is left alone.
_NUMBER_RUN = re.compile(
    rf"\b(?:an?\s+(?=(?:{_MAGNITUDE_WORD})\b))?(?:{_NUMBER_WORD})"
    rf"(?:(?:\s+and\s+|[\s-]+)(?:{_NUMBER_WORD}))*\b",
    re.I,
)
# "one" is usually a pronoun; it is read as a count only before "of" or "in".
_COUNTED = re.compile(r"\s+(?:of|in)\b", re.I)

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

_CURRENCY_SYMBOLS = {"$": "USD", "\u20ac": "EUR", "\u00a3": "GBP", "\u00a5": "JPY", "\u20b9": "INR"}
_CURRENCIES = frozenset(
    [
        "USD",
        "EUR",
        "GBP",
        "JPY",
        "INR",
        "CHF",
        "CAD",
        "AUD",
        "CNY",
        "SEK",
        "NOK",
        "DKK",
        "SGD",
        "HKD",
        "NZD",
        "KRW",
        "BRL",
        "MXN",
        "ZAR",
    ]
)
_CODES = "|".join(sorted(_CURRENCIES))

# Unit names and case-insensitive abbreviations, mapped to one canonical symbol.
_WORD_UNITS = {
    " ".join(alias.split()): canonical
    for canonical, aliases in {
        "%": ("percent", "per cent", "pct"),
        "pp": ("pp", "p.p.", "percentage point", "percentage points"),
        "pts": ("point", "points", "pts"),
        "bp": ("bp", "basis point", "basis points"),
        "ppm": ("ppm", "parts per million"),
        "ppb": ("ppb", "parts per billion"),
        "ppt": ("ppt", "parts per trillion"),
        "ms": ("ms", "msec", "msecs", "millisecond", "milliseconds"),
        "\u00b5s": ("microsecond", "microseconds"),
        "ns": ("ns", "nanosecond", "nanoseconds"),
        "s": ("s", "sec", "secs", "second", "seconds"),
        "min": ("min", "mins", "minute", "minutes"),
        "h": ("h", "hr", "hrs", "hour", "hours"),
        "d": ("day", "days"),
        "wk": ("wk", "wks", "week", "weeks"),
        "mo": ("month", "months"),
        "y": ("yr", "yrs", "year", "years"),
        "x": ("x", "\u00d7", "times", "fold"),
        "g": ("gram", "grams"),
        "kg": ("kilogram", "kilograms"),
        "mg": ("milligram", "milligrams"),
        "\u00b5g": ("microgram", "micrograms"),
        "t": ("tonne", "tonnes", "metric ton", "metric tons"),
        "lb": ("lb", "lbs"),
        "oz": ("oz",),
        "m": ("metre", "metres", "meter", "meters"),
        "km": ("kilometre", "kilometres", "kilometer", "kilometers"),
        "cm": ("centimetre", "centimetres", "centimeter", "centimeters"),
        "mm": ("millimetre", "millimetres", "millimeter", "millimeters"),
        "\u00b5m": ("micrometre", "micrometres", "micrometer", "micrometers", "micron", "microns"),
        "nm": ("nanometre", "nanometres", "nanometer", "nanometers"),
        "in": ("inch", "inches"),
        "ft": ("ft", "foot", "feet"),
        "mi": ("mile", "miles"),
        "km/h": ("km/h", "kph", "kmh"),
        "mph": ("mph",),
        "L": ("litre", "litres", "liter", "liters"),
        "mL": ("millilitre", "millilitres", "milliliter", "milliliters"),
        "Hz": ("hertz",),
        "kHz": ("kilohertz",),
        "MHz": ("megahertz",),
        "GHz": ("gigahertz",),
        "W": ("watt", "watts"),
        "mW": ("milliwatt", "milliwatts"),
        "kW": ("kilowatt", "kilowatts"),
        "MW": ("megawatt", "megawatts"),
        "GW": ("gigawatt", "gigawatts"),
        "kWh": ("kilowatt hour", "kilowatt hours"),
        "J": ("joule", "joules"),
        "V": ("volt", "volts"),
        "mV": ("millivolt", "millivolts"),
        "kV": ("kilovolt", "kilovolts"),
        "A": ("amp", "amps", "ampere", "amperes"),
        "mA": ("milliamp", "milliamps", "milliampere", "milliamperes"),
        "\u03a9": ("ohm", "ohms"),
        "Pa": ("pascal", "pascals"),
        "kPa": ("kilopascal", "kilopascals"),
        "MPa": ("megapascal", "megapascals"),
        "psi": ("psi",),
        "atm": ("atm",),
        "\u00b0C": ("celsius", "degc", "degree celsius", "degrees celsius", "degrees c"),
        "\u00b0F": ("fahrenheit", "degf", "degree fahrenheit", "degrees fahrenheit", "degrees f"),
        "K": ("kelvin",),
        "B": ("byte", "bytes"),
        "bit": ("bit", "bits"),
        "kB": ("kilobyte", "kilobytes"),
        "MB": ("megabyte", "megabytes"),
        "GB": ("gigabyte", "gigabytes"),
        "TB": ("terabyte", "terabytes"),
        "N": ("newton", "newtons"),
        "rpm": ("rpm",),
        "rps": ("rps",),
        "qps": ("qps",),
        "tps": ("tps",),
        "iops": ("iops",),
    }.items()
    for alias in aliases
}
# Unit symbols are case-sensitive: "mW" and "MW" differ by a factor of 10^9.
_SYMBOLS = frozenset(
    {
        prefix + base
        for prefix in ("", "k", "M", "G", "T", "P", "m", "\u00b5", "n", "p", "c", "d", "h")
        for base in (
            "m",
            "g",
            "s",
            "A",
            "Hz",
            "N",
            "Pa",
            "J",
            "W",
            "V",
            "\u03a9",
            "Wh",
            "B",
            "b",
            "bit",
            "bps",
            "L",
            "eV",
            "VA",
            "F",
            "mol",
            "bar",
        )
    }
    | {"%", "KB", "Kb", "KiB", "MiB", "GiB", "TiB", "dB", "dBm", "Nm", "N\u00b7m", "ml", "l"}
)
_SYMBOL_ALIASES = {"ml": "mL", "l": "L", "KB": "kB"}
_SPACED_UNIT_CHARACTERS = frozenset("\u00b5\u03a9\u00b2\u00b3^\u00b7")
_MULTIWORD_UNIT = "|".join(
    re.escape(alias).replace(r"\ ", r"[\s-]+")
    for alias in sorted((alias for alias in _WORD_UNITS if " " in alias), key=len, reverse=True)
)
_QUANTITY = re.compile(
    rf"""
    (?<![\w.])
    (?P<prefix>[$\u20ac\u00a3\u00a5\u20b9]|(?:{_CODES})\s?)?
    (?P<sign>[-\u2212+](?=\.?\d))?
    (?P<number>
        (?:\d+(?:\.\d+)?\s?[\u00d7x*\u00b7]\s?)?10\^[-\u2212+]?\d{{1,4}}(?!\d)
      | \d+(?:\.\d+)?[eE][-\u2212+]?\d{{1,4}}(?!\d)
      | \d{{1,3}}(?:,\d{{3}})+(?:\.\d+)?
      | \d+(?:\.\d+)?
      | \.\d+
    )
    (?P<scale>\s?(?:k|K|M|bn)\b(?![/\u00b7^])|\s(?:thousand|million|billion|trillion)\b)?
    (?:
        (?P<gap>\s|-)?
        (?P<unit>
            (?i:{_MULTIWORD_UNIT})(?![\w-])
          | %
          | \u00b0\s?[CFcf]\b
          | /?[^\W\d_][^\W_]*(?:[/\u00b7^*]-?[^\W_]+)*
        )
    )?
    """,
    re.X,
)
_POWER = re.compile(r"(?:(\d+(?:\.\d+)?)\s?[\u00d7x*\u00b7]\s?)?10\^([-+]?\d+)")
_SCALES = {
    "k": 1_000,
    "thousand": 1_000,
    "m": 1_000_000,
    "million": 1_000_000,
    "bn": 1_000_000_000,
    "billion": 1_000_000_000,
    "trillion": 1_000_000_000_000,
}
_RANGE_JOIN = re.compile(r"^(?:-|\u2013|\u2014|\s*(?:\u2013|\u2014|to)\s*)$")
_RANGE_AND = re.compile(r"^\s+and\s+$")
_BETWEEN = re.compile(r"\bbetween\s+$", re.I)

_IDENTIFIER = re.compile(r"(?<![\w.\-/+#])[^\W_][\w.\-/+#]*")
_VERSION = re.compile(r"\d+(?:\.\d+){2,}")


def _words(*phrases: str) -> re.Pattern[str]:
    return re.compile(
        r"\b(?:" + "|".join(phrase.replace(" ", r"\s+") for phrase in phrases) + r")\b", re.I
    )


# Order matters: bounds are matched before comparisons and negations, and
# backward causal phrases ("caused by") before forward ones ("caused").
_MARKERS: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "lower bound",
        _words(
            "at least",
            "no less than",
            "not less than",
            "no fewer than",
            "not fewer than",
            "(?:a )?minimum(?: of)?",
            "or more",
            "or greater",
            "or higher",
            "or above",
        ),
    ),
    (
        "upper bound",
        _words(
            "at most",
            "no more than",
            "not more than",
            "no greater than",
            "up to",
            "(?:a )?maximum(?: of)?",
            "or fewer",
            "or less",
            "or lower",
            "or below",
        ),
    ),
    (
        "greater",
        _words(
            "more than",
            "greater than",
            "higher than",
            "larger than",
            "bigger than",
            "longer than",
            "faster than",
            "better than",
            "above",
            "over",
            "exceed(?:s|ed|ing)?",
            "beyond",
        ),
    ),
    (
        "less",
        _words(
            "less than",
            "fewer than",
            "lower than",
            "smaller than",
            "shorter than",
            "slower than",
            "worse than",
            "below",
            "under",
            "beneath",
        ),
    ),
    ("negation", _words("not", "no", "never", "none", "neither", "nor", "without", "cannot")),
    (
        "cause of",
        _words(
            "because(?: of)?",
            "due to",
            "caused by",
            "driven by",
            "triggered by",
            "as a result of",
            "results? from",
            "resulted from",
            "owing to",
            "thanks to",
        ),
    ),
    (
        "causes",
        _words(
            "caus(?:e|es|ed|ing)",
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
            "triggers?",
            "triggered",
            "fix(?:es|ed)?",
            "prevents?",
            "prevented",
        ),
    ),
    ("association", _words(r"associat\w*", r"correlat\w*", "linked")),
    (
        "hedge",
        _words(
            "may",
            "might",
            "could",
            "possibly",
            "possible",
            "perhaps",
            "likely",
            "unlikely",
            "probably",
            "suggests?",
            "appears?",
            "seems?",
            "typically",
            "usually",
            "often",
            "sometimes",
            "occasionally",
            "generally",
            "tends?",
            "about",
            "approximately",
            "approx",
            "around",
            "roughly",
            "nearly",
            "almost",
            "estimated",
            "potentially",
            "uncertain",
            "unclear",
        ),
    ),
    (
        "booster",
        _words(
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
        ),
    ),
    (
        "condition",
        _words(
            "if",
            "when",
            "whenever",
            "where",
            "wherever",
            "provided(?: that)?",
            "given",
            "assuming",
            "in case",
        ),
    ),
    ("exclusive", _words("only", "unless", "except", "exclusively", "solely")),
    ("alternative", _words("or", "either", "alternatively", "otherwise")),
    ("before", _words("before", "prior to", "earlier than")),
    ("after", _words("after", "following", "later than", "subsequently", "afterwards")),
    (
        "up",
        _words(
            r"increas\w*",
            "ris(?:e|es|ing|en)",
            "rose",
            "grow(?:s|n|ing|th)?",
            "grew",
            r"climb\w*",
            "spik(?:e|es|ed|ing)",
            "surg(?:e|es|ed|ing)",
            "rais(?:e|es|ed|ing)",
            "went up",
            "go(?:es)? up",
        ),
    ),
    (
        "down",
        _words(
            r"decreas\w*",
            "fall(?:s|ing|en)?",
            "fell",
            "drop(?:s|ped|ping)?",
            r"declin\w*",
            r"reduc\w*",
            r"shr[iau]nk\w*",
            "lower(?:s|ed|ing)",
            "went down",
            "go(?:es)? down",
        ),
    ),
    ("improve", _words(r"improv\w*", "better", r"enhanc\w*")),
    ("worsen", _words(r"wors\w*", "worst", r"degrad\w*", r"regress\w*", r"deteriorat\w*")),
    ("success", _words(r"succe\w*", "work(?:s|ed|ing)?", "effective(?:ly|ness)?")),
    ("failure", _words(r"fail\w*", r"unsuccessful\w*", r"ineffective\w*", "broke", "broken")),
)
# Relation markers: (relation, whether the marker names its sides in reverse order).
_RELATIONS = {
    "greater": ("comparison", False),
    "less": ("comparison", True),
    "before": ("order", False),
    "after": ("order", True),
    "causes": ("cause", False),
    "cause of": ("cause", True),
}

_STOPWORDS = frozenset(
    [
        "a",
        "an",
        "the",
        "this",
        "that",
        "these",
        "those",
        "it",
        "its",
        "it's",
        "they",
        "them",
        "their",
        "theirs",
        "there",
        "here",
        "we",
        "us",
        "our",
        "you",
        "your",
        "i",
        "me",
        "my",
        "he",
        "him",
        "his",
        "she",
        "her",
        "one",
        "ones",
        "is",
        "are",
        "was",
        "were",
        "be",
        "been",
        "being",
        "am",
        "has",
        "have",
        "had",
        "having",
        "do",
        "does",
        "did",
        "doing",
        "done",
        "will",
        "would",
        "shall",
        "should",
        "can",
        "of",
        "in",
        "on",
        "at",
        "to",
        "for",
        "from",
        "by",
        "with",
        "as",
        "and",
        "but",
        "so",
        "yet",
        "then",
        "than",
        "into",
        "onto",
        "via",
        "per",
        "within",
        "across",
        "through",
        "during",
        "while",
        "out",
        "off",
        "again",
        "further",
        "once",
        "each",
        "both",
        "any",
        "some",
        "such",
        "own",
        "same",
        "other",
        "just",
        "very",
        "too",
        "how",
        "why",
        "what",
        "which",
        "who",
        "whom",
        "whose",
        "also",
    ]
)


def _stem(word: str) -> str:
    """Return a crude stem so inflections such as ``retries``/``retry`` compare equal."""
    word = word.casefold().replace("\u2019", "'").removesuffix("'s")
    for suffix, replacement, shortest in _SUFFIXES:
        if (
            word.endswith(suffix)
            and len(word) >= shortest
            and not (suffix == "s" and word.endswith(("ss", "us", "is")))
            and not (suffix == "ed" and word.endswith("eed"))
        ):
            word = word[: -len(suffix)] + replacement
            break
    return word[:-1] if len(word) > 2 and word.endswith("e") else word


_SUFFIXES = (
    ("ies", "y", 5),
    ("ied", "y", 5),
    ("ing", "", 6),
    ("ed", "", 4),
    ("es", "", 5),
    ("s", "", 4),
)
# Template words a rewording may add or drop without changing a fact.
_GENERIC = frozenset(
    _stem(word)
    for word in [
        "handle",
        "handles",
        "handled",
        "handling",
        "perform",
        "performs",
        "performed",
        "performing",
        "procedure",
        "procedures",
        "approach",
        "method",
        "recorded",
        "observed",
        "measured",
        "reported",
        "use",
        "uses",
        "used",
        "using",
        "apply",
        "applies",
        "applied",
        "step",
        "steps",
        "total",
        "overall",
        "statement",
    ]
)


@dataclass(frozen=True, slots=True)
class ClaimFacts:
    """Normalised facts of a claim.

    Attributes:
        quantities: Quantities, ranges, ratios, dates and times as normalised tokens.
        identifiers: Identifiers, versions and technical names, case-folded.
        names: Capitalised names inside a sentence, by stem.
        terms: Other content words, by stem.
        markers: Counts of marker words by family, such as ``negation``.
        relations: Compared, ordered and causally linked pairs as
            ``(relation, first, second)``.
    """

    quantities: Counter[str]
    identifiers: frozenset[str]
    names: Mapping[str, str]
    terms: Mapping[str, str]
    markers: Counter[str]
    relations: Counter[tuple[str, str, str]]


def extract_facts(text: str) -> ClaimFacts:
    """Return the normalised facts of ``text``."""
    slots: list[tuple[str, str]] = []

    def slot(kind: str, value: str) -> str:
        slots.append((kind, value))
        digits = "".join(chr(_SLOT_DIGIT + int(digit)) for digit in str(len(slots) - 1))
        return f" {_SLOT_OPEN}{digits}{_SLOT_CLOSE} "

    text = _prepare(text)
    text = _IDENTIFIER.sub(lambda match: _identifier(match[0], slot), text)
    text = _NUMBER_RUN.sub(_spell, text)
    for pattern, token in _DATES:
        text = pattern.sub(lambda match, token=token: slot("quantity", token(match)), text)
    text = _quantities(text, slot)
    for family, pattern in _MARKERS:
        text = pattern.sub(lambda _, family=family: slot("marker", family), text)

    quantities: Counter[str] = Counter()
    identifiers: set[str] = set()
    names: dict[str, str] = {}
    terms: dict[str, str] = {}
    markers: Counter[str] = Counter()
    # Anchors are the words and values relations point at. A boundary, which is
    # a marker or punctuation, ends the far side of a relation.
    anchors: list[str] = []
    boundaries: list[int] = []
    marks: list[tuple[int, str]] = []
    labelled = False
    for match in _TOKEN.finditer(text):
        labelled_before, labelled = labelled, False
        if match[1]:
            kind, value = slots[int("".join(str(ord(c) - _SLOT_DIGIT) for c in match[1]))]
            if kind == "marker":
                markers[value] += 1
                boundaries.append(len(anchors))
                if value in _RELATIONS:
                    marks.append((len(anchors), value))
                continue
            if kind == "quantity":
                quantities[value] += 1
            else:
                identifiers.add(value)
            anchors.append(value)
            continue
        if match[2]:
            boundaries.append(len(anchors))
            continue
        word = match[0].casefold()
        named = match[0][0].isupper() and not _starts_sentence(text, match.start())
        # Single capitals such as "pool A" are labels, not the article "a".
        label = named and len(word) == 1 and word != "i"
        if word in _STOPWORDS and not label:
            continue
        stem = _stem(word)
        (names if named else terms).setdefault(stem, word)
        if label and labelled_before:
            anchors[-1] = f"{anchors[-1]} {stem}"
        elif stem not in _GENERIC:
            anchors.append(stem)
            labelled = True
    relations: Counter[tuple[str, str, str]] = Counter()
    for index, family in marks:
        relation, reverse = _RELATIONS[family]
        first = anchors[index - 1] if index else ""
        # The far side is the last anchor before the next boundary: "high load", not "high".
        end = next((boundary for boundary in boundaries if boundary > index), len(anchors))
        second = anchors[end - 1] if end > index else ""
        if first == second:
            # Both sides look alike, so keep the marker to tell "faster" from "slower".
            relation = family
        elif reverse:
            first, second = second, first
        relations[relation, first, second] += 1
    return ClaimFacts(
        quantities=quantities,
        identifiers=frozenset(identifiers),
        names=names,
        terms=terms,
        markers=markers,
        relations=relations,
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
    if any(
        unicodedata.category(character) in _HIDDEN and character not in "\t\n\r"
        for character in candidate
    ):
        return ("contains control or invisible characters",)
    source, reworded = extract_facts(original), extract_facts(candidate)
    present = sorted(
        {
            value.strip()
            for value in mentioned
            if value.strip() and _mentions(value.strip(), original)
        },
        key=str.casefold,
    )
    exempt: set[str] = set()
    for value in present:
        facts = extract_facts(value)
        exempt |= facts.identifiers | facts.names.keys() | facts.terms.keys()
    problems: list[str] = []
    _compare(problems, "quantities", source.quantities, reworded.quantities)
    _compare(
        problems,
        "identifiers",
        Counter(source.identifiers - exempt),
        Counter(reworded.identifiers - exempt),
    )
    source_words = source.names.keys() | source.terms.keys() | exempt
    reworded_words = reworded.names.keys() | reworded.terms.keys() | exempt
    _compare(
        problems,
        "names",
        Counter(word for stem, word in source.names.items() if stem not in reworded_words),
        Counter(word for stem, word in reworded.names.items() if stem not in source_words),
    )
    problems.extend(_marker_changes(source, reworded))
    missing = sorted({value.casefold() for value in present if not _mentions(value, candidate)})
    if missing:
        problems.append(f"dropped condition values: {', '.join(missing)}")
    added = _unmatched(reworded.terms, source_words)
    dropped = _unmatched(source.terms, reworded_words)
    if added:
        problems.append(f"added unsupported wording: {', '.join(added)}")
    if dropped:
        problems.append(f"dropped wording: {', '.join(dropped)}")
    return tuple(problems)


def _marker_changes(source: ClaimFacts, reworded: ClaimFacts) -> list[str]:
    old, new = source.markers, reworded.markers
    problems: list[str] = []

    def changed(*families: str) -> bool:
        return [old[family] for family in families] != [new[family] for family in families]

    def relations(relation: str, facts: ClaimFacts) -> Counter[tuple[str, str, str]]:
        families = {relation, *(f for f, (kind, _) in _RELATIONS.items() if kind == relation)}
        return Counter({key: n for key, n in facts.relations.items() if key[0] in families})

    if changed("negation"):
        problems.append("changed negation")
    if new["hedge"] < old["hedge"]:
        problems.append("dropped hedging or uncertainty")
    elif new["hedge"] > old["hedge"]:
        problems.append("added hedging or uncertainty")
    if new["booster"] > old["booster"]:
        problems.append("increased certainty")
    elif new["booster"] < old["booster"]:
        problems.append("dropped certainty wording")
    if changed("lower bound", "upper bound"):
        problems.append("changed bounds")
    if new["causes"] + new["cause of"] > old["causes"] + old["cause of"]:
        problems.append("added causal wording")
    elif relations("cause", source) != relations("cause", reworded):
        problems.append("changed causal wording")
    if new["association"] < old["association"]:
        problems.append("dropped association wording")
    if new["condition"] < old["condition"] or new["exclusive"] < old["exclusive"]:
        problems.append("dropped conditions")
    elif new["exclusive"] > old["exclusive"]:
        problems.append("added exclusivity")
    if changed("alternative"):
        problems.append("changed alternatives")
    if relations("comparison", source) != relations("comparison", reworded):
        problems.append("changed comparison")
    if changed("up", "down"):
        problems.append("changed direction")
    if changed("improve", "worsen"):
        problems.append("changed polarity")
    if [old[f] > 0 for f in ("success", "failure")] != [new[f] > 0 for f in ("success", "failure")]:
        problems.append("changed outcome")
    if relations("order", source) != relations("order", reworded):
        problems.append("changed order")
    return problems


def _compare(problems: list[str], label: str, source: Counter[str], reworded: Counter[str]) -> None:
    added, removed = reworded - source, source - reworded
    if added:
        problems.append(f"added or changed {label}: {_listed(added)}")
    if removed:
        problems.append(f"dropped or changed {label}: {_listed(removed)}")


def _unmatched(terms: Mapping[str, str], other: set[str]) -> list[str]:
    return sorted(
        word for stem, word in terms.items() if stem not in other and stem not in _GENERIC
    )


def _mentions(value: str, text: str) -> bool:
    return re.search(rf"(?<![\w-]){re.escape(value)}(?![\w-])", text, re.I) is not None


def _prepare(text: str) -> str:
    text = _PRIVATE.sub("", text).replace("\u03bc", "\u00b5")
    text = _SUPERSCRIPT.sub(lambda match: "^" + match[0].translate(_SUPERSCRIPTS), text)
    for pattern, replacement in _REWRITES:
        text = pattern.sub(replacement, text)
    return text


def _identifier(token: str, slot: Callable[[str, str], str]) -> str:
    core = token.rstrip(".-/")
    if core[0].isdigit():
        known = _VERSION.fullmatch(core) is not None
    elif core in _SYMBOLS or core in _CURRENCIES or core.casefold() in _WORD_UNITS:
        known = False
    else:
        known = (
            any(character.isdigit() for character in core)
            or "_" in core
            or any(character.isupper() for character in core[1:])
            or ("." in core and any(len(part) > 1 for part in core.split(".")))
        )
    return slot("identifier", core.casefold()) + token[len(core) :] if known else token


def _spell(match: re.Match[str]) -> str:
    groups: list[list[str]] = [[]]
    words = match[0].casefold().replace("-", " ").split()
    if words[0] in {"a", "an"}:
        words[0] = "one"
    for index, word in enumerate(words):
        group = groups[-1]
        if word == "and":
            if not (group[-1] in _MAGNITUDES and words[index + 1] in _SMALL):
                groups.extend((["and"], []))
            continue
        if group and not _joins(group[-1], word):
            groups.append([])
        groups[-1].append(word)
    pieces = []
    for index, group in enumerate(groups):
        last = index == len(groups) - 1
        if (
            group[0] in _MAGNITUDES
            or group == ["and"]
            or (group == ["one"] and not (last and _COUNTED.match(match.string, match.end())))
        ):
            pieces.append(" ".join(group))
        else:
            pieces.append(str(_spelled_value(group)))
    return " ".join(pieces)


def _joins(previous: str, word: str) -> bool:
    if word in _MAGNITUDES:
        return _MAGNITUDES.get(previous, 0) < _MAGNITUDES[word]
    if previous in _MAGNITUDES:
        return True
    return _SMALL[previous] >= 20 and _SMALL[previous] % 10 == 0 and 0 < _SMALL[word] < 10


def _spelled_value(words: list[str]) -> int:
    total = current = 0
    for word in words:
        if word == "hundred":
            current = (current or 1) * 100
        elif word in _MAGNITUDES:
            total += (current or 1) * _MAGNITUDES[word]
            current = 0
        else:
            current += _SMALL[word]
    return total + current


def _iso_date(match: re.Match[str]) -> str:
    date = f"date:{match[1]}-{match[2]}-{match[3]}"
    return date if match[4] is None else f"{date}T{match[4]}:{match[5]}"


def _date(year: str, month: str, day: str | None = None) -> str:
    number = _MONTHS[month.casefold().rstrip(".")]
    if day is None:
        return f"date:{year}-{number:02d}"
    return f"date:{year}-{number:02d}-{int(day):02d}"


def _time(hour: str, minute: str, meridiem: str | None) -> str:
    value = int(hour)
    if meridiem:
        value = value % 12 + (12 if meridiem.casefold() == "p" else 0)
    return f"time:{value:02d}:{minute}"


_DATES: tuple[tuple[re.Pattern[str], Callable[[re.Match[str]], str]], ...] = (
    (re.compile(r"\b(\d{4})-(\d{2})-(\d{2})(?:[T ](\d{2}):(\d{2})(?::\d{2})?Z?)?\b"), _iso_date),
    (
        re.compile(rf"\b(\d{{1,2}})(?:st|nd|rd|th)?\s+({_MONTH})\.?,?\s+(\d{{4}})\b", re.I),
        lambda m: _date(m[3], m[2], m[1]),
    ),
    (
        re.compile(rf"\b({_MONTH})\.?\s+(\d{{1,2}})(?:st|nd|rd|th)?,?\s+(\d{{4}})\b", re.I),
        lambda m: _date(m[3], m[1], m[2]),
    ),
    (re.compile(rf"\b({_MONTH})\.?\s+(\d{{4}})\b", re.I), lambda m: _date(m[2], m[1])),
    (
        re.compile(r"\b(\d{1,2}):(\d{2})(?::\d{2})?(?:\s?([AaPp])\.?[Mm]\b\.?)?"),
        lambda m: _time(m[1], m[2], m[3]),
    ),
    (re.compile(r"\b(\d{1,2})\s?([AaPp])\.?[Mm]\b\.?"), lambda m: _time(m[1], "00", m[2])),
    (re.compile(r"\b(\d+):(\d+)\b"), lambda m: f"ratio:{m[1]}:{m[2]}"),
)


def _quantities(text: str, slot: Callable[[str, str], str]) -> str:
    found: list[tuple[int, int, str, str]] = []
    for match in _QUANTITY.finditer(text):
        raw, end = match["unit"] or "", match.end()
        prefix = (match["prefix"] or "").strip()
        currency = _CURRENCY_SYMBOLS.get(prefix, prefix)
        if raw in _CURRENCIES and not currency:
            currency, unit = raw, ""
        else:
            unit = _unit(raw, match["gap"] or "")
        if unit is None:
            unit, end = "", match.start("unit") - len(match["gap"] or "")
        value = _value(match)
        found.append((match.start(), end, f"{currency} {value}" if currency else value, unit))
    pieces: list[str] = []
    last = index = 0
    while index < len(found):
        start, end, value, unit = found[index]
        token = f"{value}{unit}"
        if index + 1 < len(found):
            following, following_end, following_value, following_unit = found[index + 1]
            gap = text[end:following]
            joined = _RANGE_JOIN.match(gap) or (
                _RANGE_AND.match(gap) and _BETWEEN.search(text[:start])
            )
            if joined and (not unit or not following_unit or unit == following_unit):
                shared = unit or following_unit
                token = f"range:{value}{shared}..{following_value}{shared}"
                end = following_end
                index += 1
        pieces.extend((text[last:start], slot("quantity", token)))
        last = end
        index += 1
    return "".join(pieces) + text[last:]


def _value(match: re.Match[str]) -> str:
    raw = match["number"].replace(",", "").replace("\u2212", "-")
    scale = (match["scale"] or "").strip().casefold()
    power = _POWER.fullmatch(raw)
    if scale or power or "e" in raw.casefold():
        # Exact arithmetic: the precision covers every written digit.
        with localcontext(prec=len(raw) + 40):
            number = (
                Decimal(power[1] or "1") * Decimal(10) ** int(power[2]) if power else Decimal(raw)
            ) * _SCALES.get(scale, 1)
            number = number.normalize()
        text = format(number, "f") if -40 < number.adjusted() < 40 else str(number)
    else:
        text = "0" + raw if raw.startswith(".") else raw
    return f"-{text}" if match["sign"] in {"-", "\u2212"} else text


def _unit(raw: str, gap: str) -> str | None:
    """Return the canonical unit, ``""`` when there is none, or ``None`` when ``raw`` is a word."""
    if not raw:
        return ""
    name = " ".join(raw.casefold().replace("-", " ").split())
    if name in _WORD_UNITS:
        return _WORD_UNITS[name]
    if raw.startswith("\u00b0"):
        return "\u00b0" + raw[-1].upper()
    if raw in _SYMBOLS:
        return _SYMBOL_ALIASES.get(raw, raw)
    if gap == "-":
        return None
    if "/" in raw:
        parts = raw.split("/")
        if not gap or any(part.casefold() in _WORD_UNITS or part in _SYMBOLS for part in parts):
            return "/".join(
                _WORD_UNITS.get(part.casefold(), _SYMBOL_ALIASES.get(part, part)) for part in parts
            )
        return None
    if not gap or _SPACED_UNIT_CHARACTERS.intersection(raw):
        return raw
    return None


def _starts_sentence(text: str, index: int) -> bool:
    before = text[:index].rstrip(" \t\r\n\"'\u201c\u2018([{*-\u2022")
    return not before or before[-1] in ".!?:;"


def _listed(counter: Counter[str]) -> str:
    return ", ".join(
        f"{token} x{count}" if count > 1 else token for token, count in sorted(counter.items())
    )
