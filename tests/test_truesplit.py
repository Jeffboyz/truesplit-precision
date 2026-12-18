"""TrueSplit test suite. One command: python3 -m unittest discover -s tests -v

The suite is organised the way the Precision lane is judged: exactness
invariants first, then named edge cases, then hostile input, then the
CLI and HTTP front ends. Property tests use a fixed seed so failures
are reproducible.
"""

import json
import random
import subprocess
import sys
import threading
import unittest
import urllib.error
import urllib.request
from fractions import Fraction
from http.server import ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from truesplit import SplitError, split_bill  # noqa: E402
from truesplit.cli import decode_payload, make_handler  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent


def bill(**overrides):
    payload = {
        "amount": "100.00",
        "currency": "USD",
        "participants": [{"name": "Ana"}, {"name": "Budi"}, {"name": "Citra"}],
    }
    payload.update(overrides)
    return payload


def shares_of(result):
    return [s["share_minor"] for s in result["shares"]]


class ExactnessTests(unittest.TestCase):
    def test_equal_split_largest_remainder_tie_by_input_order(self):
        result = split_bill(bill())
        self.assertEqual(shares_of(result), [3334, 3333, 3333])
        self.assertTrue(result["proof"]["equals_total"])

    def test_weighted_split_exact_ideals(self):
        result = split_bill(bill(participants=[
            {"name": "Ana", "weight": "2"},
            {"name": "Budi", "weight": "1"},
            {"name": "Citra", "weight": "1"},
        ]))
        self.assertEqual(shares_of(result), [5000, 2500, 2500])
        self.assertEqual(result["shares"][0]["ideal_minor"], "5000")

    def test_fraction_weight(self):
        result = split_bill(bill(amount="90.00", participants=[
            {"name": "Ana", "weight": "3/2"},
            {"name": "Budi", "weight": "3/2"},
        ]))
        self.assertEqual(shares_of(result), [4500, 4500])

    def test_tax_and_tip_on_discounted_subtotal(self):
        # 100 -> 10% off = 90 -> +10% tax +10% tip on 90 = 108 exactly.
        result = split_bill(bill(
            discount_percent="10", tax_percent="10", tip_percent="10",
            participants=[{"name": "Ana"}],
        ))
        self.assertEqual(result["total_minor"], 10800)
        self.assertEqual(result["rounding_delta_minor"], "0")

    def test_half_even_total_rounding_is_reported(self):
        # JPY 12,345 + 10% = 13,579.5 -> 13,580 (even), delta +1/2.
        result = split_bill({
            "amount": "12345", "currency": "JPY", "tax_percent": "10",
            "participants": ["Ana"],
        })
        self.assertEqual(result["exact_total_minor"], "27159/2")
        self.assertEqual(result["total_minor"], 13580)
        self.assertEqual(result["rounding_delta_minor"], "1/2")

    def test_half_even_rounds_down_to_even(self):
        # 2.5 minor units -> 2, not 3. 0.05 USD at 50% discount = 2.5c.
        result = split_bill(bill(
            amount="0.05", discount_percent="50",
            participants=[{"name": "Ana"}],
        ))
        self.assertEqual(result["total_minor"], 2)

    def test_zero_amount(self):
        result = split_bill(bill(amount="0.00"))
        self.assertEqual(shares_of(result), [0, 0, 0])
        self.assertTrue(result["proof"]["equals_total"])

    def test_one_cent_three_people(self):
        result = split_bill(bill(amount="0.01"))
        self.assertEqual(shares_of(result), [1, 0, 0])

    def test_cap_pins_and_redistributes(self):
        result = split_bill(bill(participants=[
            {"name": "Ana", "weight": "2"},
            {"name": "Budi", "weight": "1", "cap": "20.00"},
            {"name": "Citra", "weight": "1"},
        ]))
        self.assertEqual(shares_of(result), [5333, 2000, 2667])
        self.assertTrue(result["shares"][1]["capped"])

    def test_multiple_caps_water_filling(self):
        result = split_bill(bill(amount="300.00", participants=[
            {"name": "Ana", "cap": "50.00"},
            {"name": "Budi", "cap": "60.00"},
            {"name": "Citra"},
        ]))
        self.assertEqual(shares_of(result), [5000, 6000, 19000])

    def test_floor_paid_first_then_proportional(self):
        result = split_bill(bill(participants=[
            {"name": "Ana", "floor": "40.00"},
            {"name": "Budi"},
        ]))
        # Ana: 40 + half of remaining 60 = 70; Budi: 30.
        self.assertEqual(shares_of(result), [7000, 3000])

    def test_floor_and_cap_together(self):
        result = split_bill(bill(participants=[
            {"name": "Ana", "floor": "10.00", "cap": "30.00", "weight": "9"},
            {"name": "Budi", "weight": "1"},
        ]))
        self.assertEqual(shares_of(result), [3000, 7000])

    def test_three_decimal_currency(self):
        result = split_bill({
            "amount": "10.000", "currency": "BHD",
            "participants": ["Ana", "Budi", "Citra"],
        })
        self.assertEqual(shares_of(result), [3334, 3333, 3333])
        self.assertEqual(result["shares"][0]["share"], "3.334")

    def test_lowercase_currency_normalised(self):
        self.assertEqual(split_bill(bill(currency="usd"))["currency"], "USD")

    def test_deterministic_repeat(self):
        payload = bill(tax_percent="8.875", tip_percent="15")
        self.assertEqual(split_bill(payload), split_bill(payload))

    def test_property_shares_always_sum_to_total(self):
        rng = random.Random(20261219)
        currencies = [("USD", 2), ("JPY", 0), ("BHD", 3), ("IDR", 2)]
        for case in range(400):
            currency, exponent = rng.choice(currencies)
            minor = rng.randrange(0, 10**7)
            if exponent == 0:
                amount = str(minor)
            else:
                amount = f"{minor // 10**exponent}.{minor % 10**exponent:0{exponent}d}"
            people = []
            for i in range(rng.randrange(1, 9)):
                person = {
                    "name": f"P{i}",
                    "weight": rng.choice(["1", "2", "1.5", "3/7", "0.1", "13"]),
                }
                if rng.random() < 0.25:
                    cap_minor = rng.randrange(0, 2 * 10**7)
                    person["cap"] = (
                        str(cap_minor) if exponent == 0 else
                        f"{cap_minor // 10**exponent}."
                        f"{cap_minor % 10**exponent:0{exponent}d}"
                    )
                people.append(person)
            payload = {
                "amount": amount, "currency": currency,
                "tax_percent": rng.choice(["0", "8.875", "11", "2.5"]),
                "tip_percent": rng.choice(["0", "15", "20"]),
                "discount_percent": rng.choice(["0", "10", "33.333"]),
                "participants": people,
            }
            try:
                result = split_bill(payload)
            except SplitError as exc:
                # The only legitimate refusal here: caps cannot cover it.
                self.assertEqual(exc.code, "caps_below_total", f"case {case}")
                continue
            self.assertTrue(result["proof"]["equals_total"], f"case {case}")
            self.assertEqual(
                sum(shares_of(result)), result["total_minor"], f"case {case}"
            )
            for share, person in zip(result["shares"], people):
                self.assertGreaterEqual(share["share_minor"], 0)
                # Without a cap, nobody is more than 1 minor unit from ideal.
                if "cap" not in person:
                    ideal = Fraction(share["ideal_minor"])
                    self.assertLessEqual(
                        abs(Fraction(share["share_minor"]) - ideal), 1,
                        f"case {case}",
                    )


class HostileInputTests(unittest.TestCase):
    def assert_code(self, code, payload):
        with self.assertRaises(SplitError) as ctx:
            split_bill(payload)
        self.assertEqual(ctx.exception.code, code)

    def test_float_amount_rejected(self):
        self.assert_code("bad_type", bill(amount=100.00))

    def test_bool_amount_rejected(self):
        self.assert_code("bad_type", bill(amount=True))

    def test_scientific_notation_rejected(self):
        self.assert_code("bad_amount", bill(amount="1e9"))

    def test_negative_amount_rejected(self):
        self.assert_code("bad_amount", bill(amount="-5.00"))

    def test_thousands_separator_rejected(self):
        self.assert_code("bad_amount", bill(amount="1,000.00"))

    def test_unicode_digits_rejected(self):
        self.assert_code("bad_amount", bill(amount="١٠٠.٠٠"))

    def test_too_precise_for_currency_rejected_not_rounded(self):
        self.assert_code("too_precise", bill(amount="10.005"))
        self.assert_code("too_precise", {
            "amount": "100.5", "currency": "JPY", "participants": ["Ana"],
        })

    def test_absurd_amount_rejected(self):
        self.assert_code("too_large", bill(amount="99999999999999.99"))

    def test_unknown_currency_rejected(self):
        self.assert_code("bad_currency", bill(currency="XXX"))

    def test_duplicate_names_case_insensitive(self):
        self.assert_code("duplicate_name", bill(participants=[
            {"name": "Ana"}, {"name": "ANA"},
        ]))

    def test_control_character_name_rejected(self):
        self.assert_code("bad_name", bill(participants=[{"name": "Ana\x07"}]))

    def test_empty_participants_rejected(self):
        self.assert_code("bad_participants", bill(participants=[]))

    def test_zero_and_negative_weight_rejected(self):
        self.assert_code("bad_weight", bill(participants=[
            {"name": "Ana", "weight": "0"},
        ]))
        self.assert_code("bad_rational", bill(participants=[
            {"name": "Ana", "weight": "-1"},
        ]))

    def test_float_weight_rejected(self):
        self.assert_code("bad_type", bill(participants=[
            {"name": "Ana", "weight": 1.5},
        ]))

    def test_division_by_zero_weight_rejected(self):
        self.assert_code("bad_rational", bill(participants=[
            {"name": "Ana", "weight": "1/0"},
        ]))

    def test_discount_over_100_rejected(self):
        self.assert_code("bad_percent", bill(discount_percent="100.1"))

    def test_caps_below_total_rejected(self):
        self.assert_code("caps_below_total", bill(participants=[
            {"name": "Ana", "cap": "10.00"}, {"name": "Budi", "cap": "10.00"},
        ]))

    def test_floors_above_total_rejected(self):
        self.assert_code("floors_exceed_total", bill(participants=[
            {"name": "Ana", "floor": "60.00"}, {"name": "Budi", "floor": "60.00"},
        ]))

    def test_floor_above_cap_rejected(self):
        self.assert_code("floor_above_cap", bill(participants=[
            {"name": "Ana", "floor": "60.00", "cap": "50.00"},
        ]))

    def test_unknown_fields_rejected(self):
        self.assert_code("unknown_field", bill(surprise="x"))
        self.assert_code("unknown_field", bill(participants=[
            {"name": "Ana", "admin": True},
        ]))

    def test_missing_amount_rejected(self):
        payload = bill()
        del payload["amount"]
        self.assert_code("missing_field", payload)

    def test_non_object_payload_rejected(self):
        self.assert_code("bad_type", [1, 2, 3])
        self.assert_code("bad_type", "split please")

    def test_too_many_participants_rejected(self):
        self.assert_code("too_many_participants", bill(
            participants=[{"name": f"P{i}"} for i in range(1001)],
        ))


class DecodingTests(unittest.TestCase):
    def test_duplicate_json_keys_rejected(self):
        with self.assertRaises(SplitError) as ctx:
            decode_payload(b'{"amount":"1.00","amount":"2.00"}')
        self.assertEqual(ctx.exception.code, "duplicate_key")

    def test_nan_and_infinity_rejected(self):
        for raw in (b'{"amount": NaN}', b'{"amount": Infinity}'):
            with self.assertRaises(SplitError) as ctx:
                decode_payload(raw)
            self.assertEqual(ctx.exception.code, "bad_constant")

    def test_oversized_input_rejected(self):
        with self.assertRaises(SplitError) as ctx:
            decode_payload(b" " * (256 * 1024 + 1))
        self.assertEqual(ctx.exception.code, "too_large")

    def test_invalid_utf8_and_json_rejected(self):
        with self.assertRaises(SplitError) as ctx:
            decode_payload(b"\xff\xfe{}")
        self.assertEqual(ctx.exception.code, "bad_encoding")
        with self.assertRaises(SplitError) as ctx:
            decode_payload(b"{not json")
        self.assertEqual(ctx.exception.code, "bad_json")


class CliTests(unittest.TestCase):
    def run_cli(self, *args, stdin=None):
        return subprocess.run(
            [sys.executable, "-m", "truesplit", *args],
            cwd=ROOT, input=stdin, capture_output=True, text=True, timeout=30,
        )

    def test_quick_flags(self):
        proc = self.run_cli(
            "split", "--amount", "100.00", "--people", "Ana,Budi,Citra",
            "--tax", "10", "--json",
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        result = json.loads(proc.stdout)
        self.assertEqual(result["total_minor"], 11000)
        self.assertTrue(result["proof"]["equals_total"])

    def test_stdin_json(self):
        proc = self.run_cli("split", "--input", "-", stdin=json.dumps(bill()))
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("equals total: True", proc.stdout)

    def test_hostile_cli_exit_code_and_no_traceback(self):
        proc = self.run_cli(
            "split", "--amount", "1e9", "--people", "Ana",
        )
        self.assertEqual(proc.returncode, 2)
        self.assertNotIn("Traceback", proc.stderr)
        self.assertEqual(json.loads(proc.stderr)["error"]["code"], "bad_amount")

    def test_example_files(self):
        for name in ("warung-idr.json", "tokyo-jpy.json"):
            proc = self.run_cli("split", "--input", f"examples/{name}", "--json")
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertTrue(json.loads(proc.stdout)["proof"]["equals_total"])


class ServerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), make_handler())
        cls.port = cls.server.server_address[1]
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()

    def request(self, path, body=None):
        req = urllib.request.Request(
            f"http://127.0.0.1:{self.port}{path}",
            data=body,
            headers={"Content-Type": "application/json"},
            method="POST" if body is not None else "GET",
        )
        try:
            with urllib.request.urlopen(req, timeout=10) as resp:
                return resp.status, resp.read().decode()
        except urllib.error.HTTPError as exc:
            return exc.code, exc.read().decode()

    def test_demo_page_and_health(self):
        status, body = self.request("/")
        self.assertEqual(status, 200)
        self.assertIn("TrueSplit", body)
        status, body = self.request("/health")
        self.assertEqual((status, json.loads(body)), (200, {"status": "ok"}))

    def test_api_split(self):
        status, body = self.request("/api/split", json.dumps(bill()).encode())
        self.assertEqual(status, 200)
        self.assertTrue(json.loads(body)["proof"]["equals_total"])

    def test_api_hostile_input_is_structured_400(self):
        status, body = self.request(
            "/api/split", json.dumps(bill(amount="1e9")).encode()
        )
        self.assertEqual(status, 400)
        self.assertEqual(json.loads(body)["error"]["code"], "bad_amount")

    def test_unknown_route_404(self):
        status, _ = self.request("/admin")
        self.assertEqual(status, 404)


if __name__ == "__main__":
    unittest.main()


class HugeInputTests(unittest.TestCase):
    """Regression: digit-bomb inputs must be structured errors."""

    def test_amount_digit_bomb_rejected_not_crash(self):
        with self.assertRaises(SplitError):
            split_bill({"amount": "9" * 100000, "participants": ["A"]})

    def test_weight_digit_bomb_rejected_not_crash(self):
        with self.assertRaises(SplitError):
            split_bill({"amount": "10", "participants": [
                {"name": "A", "weight": "1/" + "9" * 100000}]})

    def test_percent_digit_bomb_rejected_not_crash(self):
        with self.assertRaises(SplitError):
            split_bill({"amount": "10", "tax_percent": "0." + "0" * 50000 + "1",
                        "participants": ["A"]})

    def test_unicode_normalised_duplicate_name_rejected(self):
        with self.assertRaises(SplitError):
            split_bill({"amount": "10", "participants": ["Café", "Café"]})

    def test_json_int_digit_bomb_is_structured_error(self):
        from truesplit.cli import decode_payload
        with self.assertRaises(SplitError):
            decode_payload(b'{"amount": ' + b"9" * 100000 + b"}")

    def test_json_deep_nesting_is_structured_error(self):
        from truesplit.cli import decode_payload
        with self.assertRaises(SplitError):
            decode_payload(b"[" * 100000 + b"]" * 100000)
