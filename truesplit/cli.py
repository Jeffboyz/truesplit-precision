"""Command-line and demo-server front ends for TrueSplit.

Both front ends treat input as hostile: bounded size, strict JSON
(duplicate keys and NaN/Infinity constants are rejected), and every
failure is a structured error with a stable code -- never a traceback.
"""

from __future__ import annotations

import argparse
import json
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from .core import SplitError, split_bill

MAX_INPUT_BYTES = 256 * 1024


def _no_duplicates(pairs):
    obj = {}
    for key, value in pairs:
        if key in obj:
            raise SplitError("duplicate_key", f"duplicate JSON key {key!r}")
        obj[key] = value
    return obj


def _no_constants(name):
    raise SplitError("bad_constant", f"JSON constant {name} is not allowed")


def decode_payload(raw: bytes):
    if len(raw) > MAX_INPUT_BYTES:
        raise SplitError(
            "too_large", f"input exceeds {MAX_INPUT_BYTES} bytes"
        )
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        raise SplitError("bad_encoding", "input is not valid UTF-8") from None
    try:
        return json.loads(
            text,
            object_pairs_hook=_no_duplicates,
            parse_constant=_no_constants,
        )
    except SplitError:
        raise
    except json.JSONDecodeError as exc:
        raise SplitError(
            "bad_json", f"invalid JSON at line {exc.lineno} column {exc.colno}"
        ) from None
    except (ValueError, RecursionError):
        # Integer literals past Python's digit limit, or nesting deep
        # enough to exhaust the parser stack: hostile, not a crash.
        raise SplitError("bad_json", "JSON number or nesting out of range") from None


def render_table(result: dict) -> str:
    lines = [
        f"TrueSplit  {result['currency']}  subtotal {result['subtotal']}"
        f"  total {result['total']}",
        f"exact total {result['exact_total_minor']} minor units, "
        f"rounding delta {result['rounding_delta_minor']}",
        "",
    ]
    width = max(len(s["name"]) for s in result["shares"])
    for share in result["shares"]:
        flags = []
        if share["bonus_unit"]:
            flags.append("largest-remainder +1")
        if share["capped"]:
            flags.append("capped")
        if share["floored"]:
            flags.append("floor applied")
        suffix = f"  ({'; '.join(flags)})" if flags else ""
        lines.append(
            f"  {share['name']:<{width}}  weight {share['weight']:>5}  "
            f"ideal {share['ideal_minor']:>12}  pays {share['share']:>12}{suffix}"
        )
    proof = result["proof"]
    lines += [
        "",
        f"proof: shares sum to {proof['sum_of_shares_minor']} minor units; "
        f"equals total: {proof['equals_total']}",
    ]
    return "\n".join(lines)


def _quick_payload(args) -> dict:
    names = [n.strip() for n in args.people.split(",")]
    weights = (
        [w.strip() for w in args.weights.split(",")]
        if args.weights else ["1"] * len(names)
    )
    if len(weights) != len(names):
        raise SplitError(
            "bad_weights", "--weights must have one entry per person"
        )
    return {
        "amount": args.amount,
        "currency": args.currency,
        "participants": [
            {"name": name, "weight": weight}
            for name, weight in zip(names, weights)
        ],
        "discount_percent": args.discount,
        "tax_percent": args.tax,
        "tip_percent": args.tip,
    }


DEMO_PAGE = """<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>TrueSplit - exact bill splitting</title>
<style>
 body{font-family:system-ui,sans-serif;margin:2rem auto;max-width:44rem;padding:0 1rem}
 textarea{width:100%;height:11rem;font-family:ui-monospace,monospace}
 button{padding:.6rem 1.2rem;font-size:1rem;cursor:pointer}
 table{border-collapse:collapse;margin-top:1rem}td,th{border:1px solid #999;padding:.35rem .7rem}
 .proof{font-weight:700}.err{color:#b00020;white-space:pre-wrap}
</style></head><body>
<h1>TrueSplit</h1>
<p>Exact bill splitting: no floats, shares always sum to the total,
and the audit trail shows every rounding decision. Edit the JSON and
try to break it - hostile input gets a structured error, not a crash.</p>
<textarea id="payload">{
  "amount": "100.00", "currency": "USD",
  "tax_percent": "8.875", "tip_percent": "15",
  "participants": [
    {"name": "Ana", "weight": "2"},
    {"name": "Budi", "weight": "1", "cap": "30.00"},
    {"name": "Citra", "weight": "1"}
  ]
}</textarea>
<p><button id="go">Split it exactly</button></p>
<div id="out"></div>
<script>
document.getElementById('go').onclick = async () => {
  const out = document.getElementById('out');
  let payload;
  try { payload = JSON.parse(document.getElementById('payload').value); }
  catch (e) { out.innerHTML = '<p class="err">Invalid JSON: ' + e.message + '</p>'; return; }
  const res = await fetch('/api/split', {method:'POST',
    headers:{'Content-Type':'application/json'}, body: JSON.stringify(payload)});
  const data = await res.json();
  if (!res.ok) {
    out.innerHTML = '<p class="err">' + data.error.code + ': ' + data.error.message + '</p>';
    return;
  }
  let html = '<p>Total <b>' + data.currency + ' ' + data.total + '</b> (exact '
    + data.exact_total_minor + ' minor units, rounding delta '
    + data.rounding_delta_minor + ')</p><table><tr><th>Name</th><th>Weight</th>'
    + '<th>Exact ideal (minor)</th><th>Pays</th></tr>';
  for (const s of data.shares) {
    html += '<tr><td>' + s.name + '</td><td>' + s.weight + '</td><td>'
      + s.ideal_minor + '</td><td>' + s.share + '</td></tr>';
  }
  html += '</table><p class="proof">Proof: shares sum to '
    + data.proof.sum_of_shares_minor + ' minor units; equals total: '
    + data.proof.equals_total + '</p>';
  out.innerHTML = html;
};
</script></body></html>
"""


def make_handler():
    class Handler(BaseHTTPRequestHandler):
        def _send(self, status, body: bytes, content_type: str):
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            if self.path in ("/", "/index.html"):
                self._send(200, DEMO_PAGE.encode(), "text/html; charset=utf-8")
            elif self.path == "/health":
                self._send(200, b'{"status":"ok"}', "application/json")
            else:
                self._send(404, b'{"error":{"code":"not_found","message":"no such route"}}',
                           "application/json")

        def do_POST(self):
            if self.path != "/api/split":
                self._send(404, b'{"error":{"code":"not_found","message":"no such route"}}',
                           "application/json")
                return
            try:
                length = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                length = -1
            if length < 0 or length > MAX_INPUT_BYTES:
                err = SplitError("too_large", "request body size is not acceptable")
                self._send(413, json.dumps(err.as_dict()).encode(), "application/json")
                return
            try:
                result = split_bill(decode_payload(self.rfile.read(length)))
            except SplitError as exc:
                self._send(400, json.dumps(exc.as_dict()).encode(), "application/json")
                return
            self._send(200, json.dumps(result).encode(), "application/json")

        def log_message(self, *args):  # keep demo output clean
            pass

    return Handler


def serve(host: str, port: int) -> None:
    server = ThreadingHTTPServer((host, port), make_handler())
    print(f"TrueSplit demo at http://{host}:{server.server_address[1]}/ (Ctrl+C to stop)")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(
        prog="truesplit",
        description="Split a bill exactly: no floats, shares sum to the total.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_split = sub.add_parser("split", help="split a bill from JSON or flags")
    p_split.add_argument("--input", help="JSON file path, or - for stdin")
    p_split.add_argument("--amount", help="bill amount as a decimal string")
    p_split.add_argument("--currency", default="USD")
    p_split.add_argument("--people", help="comma-separated names")
    p_split.add_argument("--weights", help="comma-separated exact weights")
    p_split.add_argument("--discount", default="0")
    p_split.add_argument("--tax", default="0")
    p_split.add_argument("--tip", default="0")
    p_split.add_argument("--json", action="store_true", help="emit JSON")

    p_serve = sub.add_parser("serve", help="run the local demo page")
    p_serve.add_argument("--host", default="127.0.0.1")
    p_serve.add_argument("--port", type=int, default=8765)

    args = parser.parse_args(argv)
    if args.command == "serve":
        serve(args.host, args.port)
        return 0

    try:
        if args.input:
            raw = sys.stdin.buffer.read() if args.input == "-" else Path(args.input).read_bytes()
            payload = decode_payload(raw)
        elif args.amount and args.people:
            payload = _quick_payload(args)
        else:
            parser.error("give either --input or both --amount and --people")
        result = split_bill(payload)
    except SplitError as exc:
        print(json.dumps(exc.as_dict()), file=sys.stderr)
        return 2
    except OSError as exc:
        err = SplitError("io_error", f"cannot read input: {exc.strerror or exc}")
        print(json.dumps(err.as_dict()), file=sys.stderr)
        return 2

    print(json.dumps(result, indent=2) if args.json else render_table(result))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
