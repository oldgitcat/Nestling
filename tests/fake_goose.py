#!/usr/bin/env python3
"""Test double for goose.

Mimics the parts of `goose run --output-format stream-json` that Nestling
parses: one message event and one complete event per line. It is clearly a
fake: the automated tests never claim a real goose run.
"""

import json
import os
import sys
import time

delay = float(os.environ.get("FAKE_GOOSE_DELAY", "0") or 0)
if delay:
    time.sleep(delay)

if os.environ.get("FAKE_GOOSE_FAIL") == "1":
    print("goose: model request failed", file=sys.stderr)
    sys.exit(3)

os.makedirs("output", exist_ok=True)
with open(os.path.join("output", "summary.txt"), "w", encoding="utf-8") as f:
    f.write("Zusammenfassung ok")

print("   __( O)>  ● fake goose session")
print(
    json.dumps(
        {
            "type": "message",
            "message": {
                "role": "assistant",
                "content": [{"type": "text", "text": "Zusammenfassung ok"}],
            },
        }
    )
)
print(
    json.dumps(
        {
            "type": "complete",
            "status": "completed",
            "input_tokens": 10,
            "output_tokens": 5,
            "total_tokens": 15,
        }
    )
)
