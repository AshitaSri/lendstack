"""veil step 1: find personal data in text with patterns + checksums.

A pattern finds candidates ("9 digits in a 3-2-4 shape"); a validity check removes look-alikes
that cannot be real ("SSNs never start with 000, 666 or 9", "card numbers pass the Luhn check").
That second step is what keeps false alarms low: order numbers, dates and amounts are digits too.

Entities:
  SSN             123-45-6789 / 123 45 6789, or 9 plain digits right after "SSN"/"social";
                  the SSA's never-issued ranges excluded
  CREDIT_CARD     13-19 digits (spaces/dashes allowed) that pass the Luhn checksum
  ROUTING_NUMBER  9 digits passing the ABA checksum, right after "routing" / "ABA"
  BANK_ACCOUNT    6-17 digits right after "account" / "acct"
  PHONE           US numbers: (214) 555-0147, 214-555-0147, +1 214 555 0147 ..., or 10 plain
                  digits right after "phone" / "call" / "tel"
  EMAIL           name@domain.tld
  LOAN_NUMBER     the lender's own loan IDs: LN-00001234
  ADDRESS         US street addresses: house number + street name + a USPS street suffix
                  (Publication 28), optional Apt/Suite: "17066 Heather Grove Apt. 915"

Names need language understanding, not patterns: names.py adds them.
"""

import re
from dataclasses import dataclass


@dataclass(frozen=True)
class Entity:
    type: str
    start: int
    end: int
    text: str


# ---------- validity checks ----------


def valid_ssn(area: str, group: str, serial: str) -> bool:
    """SSA rules: area 000, 666 and 900-999 are never issued; group 00 and serial 0000 neither."""
    return area not in {"000", "666"} and area[0] != "9" and group != "00" and serial != "0000"


def luhn_ok(digits: str) -> bool:
    """Card check digit: double every second digit from the right; the total must end in 0."""
    total = 0
    for i, ch in enumerate(reversed(digits)):
        d = int(ch)
        if i % 2 == 1:
            d = d * 2 - 9 if d > 4 else d * 2
        total += d
    return total % 10 == 0


def aba_ok(digits: str) -> bool:
    """US bank routing number checksum: 3-7-1 weights over the 9 digits, total ends in 0."""
    if len(digits) != 9:
        return False
    d = [int(c) for c in digits]
    return (3 * (d[0] + d[3] + d[6]) + 7 * (d[1] + d[4] + d[7]) + (d[2] + d[5] + d[8])) % 10 == 0


# ---------- patterns ----------

# (?<![\w-]) / (?![\w-]): not glued to other digits, letters or dashes (e.g. inside an order ID)
SSN = re.compile(r"(?<![\w-])(\d{3})[- ](\d{2})[- ](\d{4})(?![\w-])")
CARD = re.compile(r"(?<![\w-])(?:\d[ -]?){12,18}\d(?![\w-])")
NINE_DIGITS = re.compile(r"(?<![\w-])\d{9}(?![\w-])")
TEN_DIGITS = re.compile(r"(?<![\w-])[2-9]\d{2}[2-9]\d{6}(?![\w-])")
ACCOUNT_DIGITS = re.compile(r"(?<![\w-])\d{6,17}(?![\w-])")
PHONE = re.compile(
    r"(?<![\w-])(?:\+?1[ .-]?)?"  # optional country code
    r"(?:\(([2-9]\d{2})\)\s?|([2-9]\d{2})[ .-])"  # area code: (214) or 214-
    r"[2-9]\d{2}[ .-]\d{4}(?![\w-])"  # exchange + line: 555-0147
)
EMAIL = re.compile(r"(?<![\w.+-])[\w.+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,}\b")
LOAN_NUMBER = re.compile(r"\bLN-\d{8}\b")

# USPS Publication 28, Appendix C1 street suffixes (full words) + the most common abbreviations.
STREET_SUFFIXES = """
Alley Avenue Ave Bend Blvd Boulevard Branch Bridge Brook Brooks Burg Burgs Bypass Camp Canyon
Cape Causeway Center Centers Cir Circle Circles Cliff Cliffs Club Common Corner Corners Course
Court Courts Cove Coves Creek Crescent Crest Crossing Crossroad Ct Curve Dale Dam Divide Dr
Drive Drives Estate Estates Expressway Extension Extensions Fall Falls Ferry Field Fields Flat
Flats Ford Fords Forest Forge Forges Fork Forks Fort Freeway Garden Gardens Gateway Glen Glens
Green Greens Grove Groves Harbor Harbors Haven Heights Highway Hill Hills Hollow Hwy Inlet
Island Islands Isle Junction Junctions Key Keys Knoll Knolls Lake Lakes Land Landing Lane Light
Lights Ln Loaf Lock Locks Lodge Loop Mall Manor Manors Meadow Meadows Mews Mill Mills Mission
Motorway Mount Mountain Mountains Neck Orchard Oval Overpass Park Parks Parkway Parkways Pass
Passage Path Pike Pine Pines Pkwy Pl Place Plain Plains Plaza Point Points Port Ports Prairie
Radial Ramp Ranch Rapid Rapids Rd Rest Ridge Ridges River Road Roads Route Row Rue Run Shoal
Shoals Shore Shores Skyway Spring Springs Spur Spurs Sq Square Squares St Station Stravenue
Stream Street Streets Summit Ter Terrace Throughway Trace Track Trafficway Trail Trl Tunnel
Turnpike Underpass Union Unions Valley Valleys Via Viaduct View Views Village Villages Ville
Vista Walk Walks Wall Way Ways Well Wells
""".split()  # noqa: SIM905 (a word list reads better as text)
ADDRESS = re.compile(
    r"\b\d{1,6}\s+(?:[A-Z][a-z]+\s+){1,3}"  # house number + 1-3 capitalised street-name words
    rf"(?:{'|'.join(STREET_SUFFIXES)})\b\.?"  # USPS suffix
    r"(?:\s+(?:Apt\.?|Suite|Unit|#)\s*\w+)?"  # optional unit
)


def _right_before(words: str) -> re.Pattern:
    """The context word must come directly before the number: "account 123", "acct no: 123",
    "SSN on file 123". Anywhere nearby is not enough: in "acct 123, reference 456" the 456 is
    not an account number."""
    filler = r"(?:\s+(?:number|no\.?|num|#|is|on\s+file))*"
    return re.compile(rf"\b(?:{words}){filler}\s*[:#]?\s*$", re.IGNORECASE)


ROUTING_WORDS = _right_before(r"routing|aba|rtn|transit")
ACCOUNT_WORDS = _right_before(r"account|acct|a/c")
SSN_WORDS = _right_before(r"ssn|social(?:\s+security)?")
PHONE_WORDS = _right_before(r"phone|call|tel|cell|mobile")


def has_context(text: str, start: int, words: re.Pattern) -> bool:
    return bool(words.search(text[max(0, start - 40) : start]))


def _ssns(text: str):
    for m in SSN.finditer(text):
        if valid_ssn(*m.groups()):
            yield Entity("SSN", m.start(), m.end(), m.group())
    for m in NINE_DIGITS.finditer(text):
        d = m.group()
        if valid_ssn(d[:3], d[3:5], d[5:]) and has_context(text, m.start(), SSN_WORDS):
            yield Entity("SSN", m.start(), m.end(), d)


def _plain_phones(text: str):
    for m in TEN_DIGITS.finditer(text):
        if has_context(text, m.start(), PHONE_WORDS):
            yield Entity("PHONE", m.start(), m.end(), m.group())


def _cards(text: str):
    for m in CARD.finditer(text):
        digits = re.sub(r"\D", "", m.group())
        if 13 <= len(digits) <= 19 and luhn_ok(digits):
            yield Entity("CREDIT_CARD", m.start(), m.end(), m.group())


def _routing_numbers(text: str):
    for m in NINE_DIGITS.finditer(text):
        if aba_ok(m.group()) and has_context(text, m.start(), ROUTING_WORDS):
            yield Entity("ROUTING_NUMBER", m.start(), m.end(), m.group())


def _bank_accounts(text: str):
    for m in ACCOUNT_DIGITS.finditer(text):
        if has_context(text, m.start(), ACCOUNT_WORDS):
            yield Entity("BANK_ACCOUNT", m.start(), m.end(), m.group())


def _simple(entity_type: str, pattern: re.Pattern):
    def find(text: str):
        for m in pattern.finditer(text):
            yield Entity(entity_type, m.start(), m.end(), m.group())

    return find


# Order = priority when two finds overlap: a routing number is also "digits after 'account'".
DETECTORS = [
    _ssns,
    _cards,
    _routing_numbers,
    _simple("EMAIL", EMAIL),
    _simple("PHONE", PHONE),
    _plain_phones,
    _simple("LOAN_NUMBER", LOAN_NUMBER),
    _simple("ADDRESS", ADDRESS),
    _bank_accounts,
]


def detect(text: str) -> list[Entity]:
    """All entities in `text`, in reading order, without overlaps (earlier detectors win)."""
    found: list[Entity] = []
    for detector in DETECTORS:
        for entity in detector(text):
            if not any(entity.start < f.end and f.start < entity.end for f in found):
                found.append(entity)
    return sorted(found, key=lambda e: e.start)
