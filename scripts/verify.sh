#!/bin/sh
# End-to-end verification: test suite + examples + hostile input.
set -eu
cd "$(dirname "$0")/.."
python3 -m unittest discover -s tests
python3 -m truesplit split --input examples/warung-idr.json >/dev/null
python3 -m truesplit split --input examples/tokyo-jpy.json >/dev/null
if python3 -m truesplit split --input examples/hostile.json 2>/dev/null; then
  echo "FAIL: hostile example was accepted" >&2; exit 1
fi
echo "VERIFY OK"
