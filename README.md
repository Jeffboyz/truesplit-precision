# TrueSplit — Code Olympics Winter Championship 2026 · Precision

**Discipline: Precision** (correctness under hostile input; ship your own
test suite, one command). Solo entry, built inside the 72-hour window
(18 Dec 18:00 UTC – 21 Dec 18:00 UTC 2026).

TrueSplit splits a bill **exactly**. Most splitters use floats and round
each share independently, so the shares quietly stop adding up to the
bill. TrueSplit never lets money touch a float:

- Amounts are parsed from strings into **integer minor units** using the
  currency's ISO 4217 exponent (JPY 0, USD/IDR 2, BHD 3, …).
- Weights, discount, tax and tip are exact **`fractions.Fraction`** values.
- The total is rounded **half-to-even** to a whole minor unit — and the
  exact total plus rounding delta are printed in the audit output.
- Shares are allocated by **largest remainder** (ties by input order),
  with per-person **floors** paid first and **caps** enforced by
  water-filling redistribution. The shares always sum to the total, and
  the output carries a machine-checkable `proof` block saying so.
- Hostile input fails loudly with a stable error code, never a
  traceback and never a silent rounding: float amounts, `1e9`,
  thousands separators, non-ASCII digits, `10.005` USD (too precise),
  duplicate names, duplicate JSON keys, `NaN`, oversized payloads,
  caps that cannot cover the bill, floors that exceed it.

## Run it (Python 3.10+, standard library only, nothing to install)

```bash
# 10-second demo
python3 -m truesplit split --input examples/warung-idr.json

# quick flags
python3 -m truesplit split --amount 100.00 --people Ana,Budi,Citra --tax 8.875 --tip 15

# JSON in, JSON out (file or stdin)
python3 -m truesplit split --input examples/tokyo-jpy.json --json
cat examples/warung-idr.json | python3 -m truesplit split --input - --json

# local demo page + API (http://127.0.0.1:8765/)
python3 -m truesplit serve
```

## Test it — one command

```bash
python3 -m unittest discover -s tests -v
```

57 tests: exactness invariants (including a seeded 400-case property
test asserting shares always sum to the total and uncapped shares stay
within one minor unit of their exact ideal), named edge cases
(half-even rounding, 0- and 3-decimal currencies, caps, floors,
one cent split three ways), hostile input (including digit-bomb strings,
deeply nested JSON and Unicode-normalisation duplicate names), strict
JSON decoding, the CLI as a subprocess, and the HTTP demo server on an
ephemeral port.

`scripts/verify.sh` runs the suite plus the examples and the hostile
example end to end. `python3 scripts/fuzz.py 20000` runs a seeded
adversarial fuzzer: random valid bills must satisfy every invariant and
mutated hostile payloads must fail with structured errors, never crash.

## Input format

```json
{
  "amount": "137500.00",
  "currency": "IDR",
  "discount_percent": "10",
  "tax_percent": "11",
  "tip_percent": "0",
  "participants": [
    {"name": "Jef", "weight": "2"},
    {"name": "Ana", "weight": "1"},
    {"name": "Budi", "weight": "3/2", "cap": "40000.00"},
    {"name": "Citra", "weight": "1", "floor": "10000.00"}
  ]
}
```

All money/weight/percent values are **strings** (or integers) so they
can be parsed exactly; JSON floats are rejected on purpose. Weights
accept decimals (`"1.5"`) and fractions (`"3/2"`).

## Decisions worth knowing

1. **Order of operations:** discount first; tax and tip are both
   charged on the discounted subtotal. Documented here, pinned by a test.
2. **No silent rounding:** an amount with more fractional digits than
   the currency supports is an error, not a rounding opportunity.
3. **Deterministic ties:** equal remainders are resolved by input
   order, so the same input always produces byte-identical output.
4. **Caps/floors are feasibility-checked:** if caps cannot cover the
   total or floors exceed it, TrueSplit says so instead of inventing
   money or losing it.
5. **Bounded everything:** ≤1000 participants, ≤256 KiB input, amount
   and percent ceilings — hostile payloads get a structured error.

## Layout

```
truesplit/core.py   exact arithmetic, parsing, allocation (the product)
truesplit/cli.py    CLI + local demo server, strict JSON decoding
tests/              the one-command suite described above
examples/           warung-idr.json · tokyo-jpy.json · hostile.json
scripts/verify.sh   suite + examples, end to end
demo/               recorded demo transcript + short video
```

## AI tools disclosure (R7)

AI assistance (Muse) was used to write and test this code inside the
build window, under the entrant's direction. The design decisions
above are the entrant's to explain; every claim in this README is
backed by a test in `tests/` or an example in `examples/`.
