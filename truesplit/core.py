"""TrueSplit core: exact bill splitting with rational arithmetic.

Design rule: money never touches a float. Amounts become integer minor
units, weights and percentages become fractions.Fraction, and every share
is derived from an exact ideal value. The only rounding in the system is
(a) the final total, rounded half-to-even to a whole minor unit, and
(b) largest-remainder allocation, which guarantees the shares sum to the
total exactly. Both roundings are reported in the audit output instead
of being hidden.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from fractions import Fraction

# ISO 4217 minor-unit exponents for the currencies TrueSplit accepts.
# Unknown codes are rejected loudly rather than guessed.
CURRENCY_EXPONENTS = {
    "IDR": 2, "USD": 2, "EUR": 2, "GBP": 2, "SGD": 2, "MYR": 2,
    "THB": 2, "PHP": 2, "INR": 2, "AUD": 2, "CAD": 2, "CHF": 2,
    "CNY": 2, "HKD": 2, "NZD": 2, "ZAR": 2, "BRL": 2, "MXN": 2,
    "JPY": 0, "KRW": 0, "VND": 0, "CLP": 0, "ISK": 0,
    "BHD": 3, "KWD": 3, "OMR": 3, "JOD": 3, "TND": 3,
}

MAX_PARTICIPANTS = 1000
MAX_MINOR_UNITS = 10**15          # 10 trillion major units at exponent 2
MAX_NAME_LENGTH = 64
MAX_WEIGHT = Fraction(10**6)
MAX_PERCENT = Fraction(1000)      # 1000% tax/tip is already absurd; cap it
MAX_NUMERIC_TEXT = 40             # longer digit strings are hostile, not money

_AMOUNT_RE = re.compile(r"^(0|[1-9][0-9]*)(?:\.([0-9]+))?$")
_RATIONAL_RE = re.compile(
    r"^(0|[1-9][0-9]*)(?:\.([0-9]+)|/([1-9][0-9]*))?$"
)


class SplitError(ValueError):
    """A user-input error with a stable machine-readable code."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message

    def as_dict(self) -> dict:
        return {"error": {"code": self.code, "message": self.message}}


def _reject_bool(value, field: str) -> None:
    if isinstance(value, bool):
        raise SplitError("bad_type", f"{field} must not be a boolean")


def parse_amount(value, currency: str, field: str = "amount") -> int:
    """Parse a decimal string into integer minor units, exactly.

    Rejects floats (already lossy), signs, exponents, thousands
    separators, non-ASCII digits, and more fractional digits than the
    currency can represent -- silently rounding money is how splits
    stop adding up.
    """
    _reject_bool(value, field)
    if not isinstance(value, str):
        raise SplitError(
            "bad_type",
            f"{field} must be a string like \"12.34\", not "
            f"{type(value).__name__}; numbers in JSON are floats and "
            "cannot represent money exactly",
        )
    text = value.strip()
    if len(text) > MAX_NUMERIC_TEXT:
        raise SplitError("too_large", f"{field} has too many digits")
    match = _AMOUNT_RE.match(text)
    if not match:
        raise SplitError(
            "bad_amount",
            f"{field} {value!r} is not a plain non-negative decimal "
            "(no sign, exponent, separators, or non-ASCII digits)",
        )
    exponent = CURRENCY_EXPONENTS[currency]
    whole, frac = match.group(1), match.group(2) or ""
    if len(frac) > exponent:
        raise SplitError(
            "too_precise",
            f"{field} {value!r} has {len(frac)} fractional digits but "
            f"{currency} supports {exponent}; refusing to round silently",
        )
    minor = int(whole) * 10**exponent + int(frac.ljust(exponent, "0") or 0)
    if minor > MAX_MINOR_UNITS:
        raise SplitError("too_large", f"{field} exceeds the supported maximum")
    return minor


def parse_rational(value, field: str) -> Fraction:
    """Parse a weight/percent as an exact Fraction from string or int."""
    _reject_bool(value, field)
    if isinstance(value, int):
        if abs(value) > 10**7:
            raise SplitError("too_large", f"{field} is out of range")
        return Fraction(value)
    if not isinstance(value, str):
        raise SplitError(
            "bad_type",
            f"{field} must be a string like \"1.5\" or \"3/2\", not "
            f"{type(value).__name__}",
        )
    text = value.strip()
    if len(text) > MAX_NUMERIC_TEXT:
        raise SplitError("too_large", f"{field} has too many digits")
    match = _RATIONAL_RE.match(text)
    if not match:
        raise SplitError(
            "bad_rational",
            f"{field} {value!r} is not a plain decimal or fraction",
        )
    whole, frac, denom = match.group(1), match.group(2), match.group(3)
    if denom is not None:
        return Fraction(int(whole), int(denom))
    if frac:
        scale = 10 ** len(frac)
        return Fraction(int(whole) * scale + int(frac), scale)
    return Fraction(int(whole))


def format_minor(minor: int, currency: str) -> str:
    exponent = CURRENCY_EXPONENTS[currency]
    sign = "-" if minor < 0 else ""
    minor = abs(minor)
    if exponent == 0:
        return f"{sign}{minor:,}"
    whole, frac = divmod(minor, 10**exponent)
    return f"{sign}{whole:,}.{frac:0{exponent}d}"


@dataclass(frozen=True)
class Participant:
    name: str
    weight: Fraction
    cap_minor: int | None
    floor_minor: int


def _parse_participant(raw, index: int, currency: str) -> Participant:
    if isinstance(raw, str):
        raw = {"name": raw}
    if not isinstance(raw, dict):
        raise SplitError("bad_type", f"participants[{index}] must be an object")
    unknown = set(raw) - {"name", "weight", "cap", "floor"}
    if unknown:
        raise SplitError(
            "unknown_field",
            f"participants[{index}] has unknown field(s): "
            + ", ".join(sorted(unknown)),
        )
    name = raw.get("name")
    if not isinstance(name, str):
        raise SplitError("bad_type", f"participants[{index}].name must be a string")
    name = unicodedata.normalize("NFC", name.strip())
    if not name or len(name) > MAX_NAME_LENGTH:
        raise SplitError(
            "bad_name",
            f"participants[{index}].name must be 1-{MAX_NAME_LENGTH} characters",
        )
    if any(unicodedata.category(ch).startswith("C") for ch in name):
        raise SplitError(
            "bad_name", f"participants[{index}].name contains control characters"
        )
    weight = parse_rational(raw.get("weight", "1"), f"participants[{index}].weight")
    if weight <= 0 or weight > MAX_WEIGHT:
        raise SplitError(
            "bad_weight", f"participants[{index}].weight must be in (0, 1000000]"
        )
    cap = None
    if raw.get("cap") is not None:
        cap = parse_amount(raw["cap"], currency, f"participants[{index}].cap")
    floor = 0
    if raw.get("floor") is not None:
        floor = parse_amount(raw["floor"], currency, f"participants[{index}].floor")
    if cap is not None and floor > cap:
        raise SplitError(
            "floor_above_cap",
            f"participants[{index}] floor exceeds cap for {name!r}",
        )
    return Participant(name=name, weight=weight, cap_minor=cap, floor_minor=floor)


def _round_half_even(value: Fraction) -> int:
    floor = value.numerator // value.denominator
    remainder = value - floor
    if remainder > Fraction(1, 2):
        return floor + 1
    if remainder < Fraction(1, 2):
        return floor
    return floor if floor % 2 == 0 else floor + 1


def _allocate(total: int, people: list[Participant]) -> list[dict]:
    """Largest-remainder allocation with floors and caps.

    Floors are paid first. The remainder is split proportionally; anyone
    whose ideal share would exceed their cap is pinned at the cap and
    the excess is redistributed among the rest (water-filling). Finally
    each ideal is floored and the leftover minor units go, one each, to
    the largest fractional remainders, ties broken by input order so
    the result is deterministic and reproducible.
    """
    floor_sum = sum(p.floor_minor for p in people)
    if floor_sum > total:
        raise SplitError(
            "floors_exceed_total",
            "the sum of participant floors exceeds the bill total",
        )
    caps = [p.cap_minor for p in people]
    if all(c is not None for c in caps) and sum(caps) < total:
        raise SplitError(
            "caps_below_total",
            "the sum of participant caps is below the bill total; "
            "someone has to pay the rest",
        )

    remaining = total - floor_sum
    headroom = [
        None if p.cap_minor is None else p.cap_minor - p.floor_minor
        for p in people
    ]
    ideal_extra: list[Fraction | None] = [None] * len(people)
    active = list(range(len(people)))
    pool = Fraction(remaining)
    while active:
        weight_sum = sum(people[i].weight for i in active)
        pinned = [
            i for i in active
            if headroom[i] is not None
            and pool * people[i].weight / weight_sum > headroom[i]
        ]
        if not pinned:
            for i in active:
                ideal_extra[i] = pool * people[i].weight / weight_sum
            break
        for i in pinned:
            ideal_extra[i] = Fraction(headroom[i])
            pool -= headroom[i]
            active.remove(i)

    shares, remainders = [], []
    for i, person in enumerate(people):
        extra_floor = ideal_extra[i].numerator // ideal_extra[i].denominator
        shares.append(person.floor_minor + extra_floor)
        remainders.append(ideal_extra[i] - extra_floor)

    leftover = total - sum(shares)
    order = sorted(range(len(people)), key=lambda i: (-remainders[i], i))
    bonus = [False] * len(people)
    for i in order:
        if leftover == 0:
            break
        if caps[i] is not None and shares[i] >= caps[i]:
            continue
        shares[i] += 1
        bonus[i] = True
        leftover -= 1
    if leftover != 0:  # pragma: no cover - guarded by the cap check above
        raise SplitError("unallocatable", "could not allocate the full total")

    return [
        {
            "name": p.name,
            "weight": str(p.weight),
            "ideal_minor": str(p.floor_minor + ideal_extra[i]),
            "share_minor": shares[i],
            "remainder": str(remainders[i]),
            "bonus_unit": bonus[i],
            "capped": caps[i] is not None and shares[i] == caps[i],
            "floored": p.floor_minor > 0,
        }
        for i, p in enumerate(people)
    ]


def split_bill(payload) -> dict:
    """Split one bill. `payload` is the decoded JSON object (a dict)."""
    if not isinstance(payload, dict):
        raise SplitError("bad_type", "input must be a JSON object")
    unknown = set(payload) - {
        "amount", "currency", "participants",
        "discount_percent", "tax_percent", "tip_percent",
    }
    if unknown:
        raise SplitError(
            "unknown_field", "unknown field(s): " + ", ".join(sorted(unknown))
        )
    currency = payload.get("currency", "USD")
    if not isinstance(currency, str) or currency.upper() not in CURRENCY_EXPONENTS:
        raise SplitError(
            "bad_currency",
            f"currency {currency!r} is not supported; use one of: "
            + ", ".join(sorted(CURRENCY_EXPONENTS)),
        )
    currency = currency.upper()
    if "amount" not in payload:
        raise SplitError("missing_field", "amount is required")
    subtotal = parse_amount(payload["amount"], currency)

    percents = {}
    for field in ("discount_percent", "tax_percent", "tip_percent"):
        value = parse_rational(payload.get(field, "0"), field)
        limit = Fraction(100) if field == "discount_percent" else MAX_PERCENT
        if value < 0 or value > limit:
            raise SplitError("bad_percent", f"{field} must be between 0 and {limit}")
        percents[field] = value

    raw_people = payload.get("participants")
    if not isinstance(raw_people, list) or not raw_people:
        raise SplitError("bad_participants", "participants must be a non-empty list")
    if len(raw_people) > MAX_PARTICIPANTS:
        raise SplitError(
            "too_many_participants",
            f"at most {MAX_PARTICIPANTS} participants are supported",
        )
    people = [_parse_participant(raw, i, currency) for i, raw in enumerate(raw_people)]
    seen: dict[str, str] = {}
    for person in people:
        key = person.name.casefold()
        if key in seen:
            raise SplitError(
                "duplicate_name",
                f"duplicate participant name {person.name!r} "
                f"(already present as {seen[key]!r})",
            )
        seen[key] = person.name

    # Order of operations, documented and tested: discount first, then
    # tax and tip are both charged on the discounted subtotal.
    discounted = Fraction(subtotal) * (1 - percents["discount_percent"] / 100)
    exact_total = discounted * (
        1 + (percents["tax_percent"] + percents["tip_percent"]) / 100
    )
    total = _round_half_even(exact_total)

    shares = _allocate(total, people)
    for share in shares:
        share["share"] = format_minor(share["share_minor"], currency)

    return {
        "currency": currency,
        "subtotal_minor": subtotal,
        "subtotal": format_minor(subtotal, currency),
        "discount_percent": str(percents["discount_percent"]),
        "tax_percent": str(percents["tax_percent"]),
        "tip_percent": str(percents["tip_percent"]),
        "exact_total_minor": str(exact_total),
        "total_minor": total,
        "total": format_minor(total, currency),
        "rounding_delta_minor": str(Fraction(total) - exact_total),
        "shares": shares,
        "proof": {
            "sum_of_shares_minor": sum(s["share_minor"] for s in shares),
            "equals_total": sum(s["share_minor"] for s in shares) == total,
            "method": (
                "exact rational ideals, floors first, capped "
                "water-filling, largest-remainder leftover, "
                "ties by input order"
            ),
        },
    }
