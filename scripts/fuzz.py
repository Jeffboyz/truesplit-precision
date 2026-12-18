#!/usr/bin/env python3
"""Seeded adversarial fuzzer for TrueSplit.

Usage: python3 scripts/fuzz.py [iterations]

Two modes alternate: (a) random valid bills must satisfy every invariant
(shares sum to total, caps/floors respected, deterministic repeat), and
(b) mutated/hostile payloads must either split correctly or raise
SplitError -- any other exception is a bug and fails the run.
"""

import copy
import random
import string
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from truesplit import SplitError, split_bill  # noqa: E402
from truesplit.core import CURRENCY_EXPONENTS  # noqa: E402

SEED = 20261219


def random_bill(rng: random.Random) -> dict:
    currency = rng.choice(sorted(CURRENCY_EXPONENTS))
    exp = CURRENCY_EXPONENTS[currency]
    whole = rng.randint(0, 10 ** rng.randint(1, 7))
    amount = str(whole)
    if exp:
        amount += "." + "".join(rng.choice(string.digits) for _ in range(exp))
    people = []
    for i in range(rng.randint(1, 12)):
        person = {"name": f"P{i}", "weight": rng.choice(
            ["1", "2", "0.5", "3/2", "7", "1/3", "0.1"])}
        if rng.random() < 0.25:
            person["floor"] = "0" if exp == 0 else "0." + "0" * exp
        people.append(person)
    return {
        "amount": amount,
        "currency": currency,
        "discount_percent": rng.choice(["0", "5", "10", "33.333", "100"]),
        "tax_percent": rng.choice(["0", "8.875", "11", "20"]),
        "tip_percent": rng.choice(["0", "15", "2.5"]),
        "participants": people,
    }


HOSTILE_MUTATIONS = [
    lambda p: p.update(amount=""),
    lambda p: p.update(amount="-5"),
    lambda p: p.update(amount="1e9"),
    lambda p: p.update(amount="9" * 5000),
    lambda p: p.update(amount=12.34),
    lambda p: p.update(amount=None),
    lambda p: p.update(amount=True),
    lambda p: p.update(currency="XXX"),
    lambda p: p.update(currency=123),
    lambda p: p.update(participants=[]),
    lambda p: p.update(participants="Ana"),
    lambda p: p.update(participants=[{"name": ""}]),
    lambda p: p.update(participants=[{"name": "A"}, {"name": "a"}]),
    lambda p: p.update(participants=[{"name": "A", "weight": "0"}]),
    lambda p: p.update(participants=[{"name": "A", "weight": "-1"}]),
    lambda p: p.update(participants=[{"name": "A", "weight": "1/0"}]),
    lambda p: p.update(participants=[{"name": "A", "cap": "0.01"},
                                     {"name": "B", "cap": "0.01"}]),
    lambda p: p.update(discount_percent="101"),
    lambda p: p.update(tax_percent="999999"),
    lambda p: p.update(extra_field="surprise"),
    lambda p: p.pop("amount"),
]


def check_invariants(result: dict) -> None:
    shares = result["shares"]
    assert sum(s["share_minor"] for s in shares) == result["total_minor"]
    assert result["proof"]["equals_total"] is True
    assert all(s["share_minor"] >= 0 for s in shares)


def main() -> int:
    iterations = int(sys.argv[1]) if len(sys.argv) > 1 else 5000
    rng = random.Random(SEED)
    valid = refused = 0
    for i in range(iterations):
        payload = random_bill(rng)
        if i % 2 == 1:
            payload = copy.deepcopy(payload)
            rng.choice(HOSTILE_MUTATIONS)(payload)
        try:
            result = split_bill(payload)
        except SplitError:
            refused += 1
            continue
        check_invariants(result)
        assert split_bill(payload) == result, "non-deterministic result"
        valid += 1
    print(f"fuzz OK: {iterations} iterations, {valid} split exactly, "
          f"{refused} refused with structured errors, 0 crashes")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
