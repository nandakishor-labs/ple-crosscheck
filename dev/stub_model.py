#!/usr/bin/env python3
"""A stub OpenAI-compatible model, so the harness can be exercised offline.

It answers the way a competent model would on the fixture task: a work order in
the survey step, two tool calls plus a summary in the build step, and PASS in
the review step. Used by dev/run_local.sh; never part of a submission run.
"""

import json
import re
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

KZ = 0.90
KZT = 1.0
KD = 0.85
V = 115.0
G = 0.85
CF = 0.9
LENGTH = 120.0
HEIGHT = 24.0
DEPTH = 120.0
SPAN = 80.0

QZ = 0.00256 * KZ * KZT * KD * V * V
AREA = LENGTH * HEIGHT
F = QZ * G * CF * AREA
V_SHEAR = F / DEPTH

PLAN = """## DELIVERABLES
- /app/out/wind_report.md | markdown | the wind pressure and diaphragm shear calculation with sources
- /app/out/diaphragm_shear.csv | csv | direction,total_shear_lb,unit_shear_plf

## BINDING CONSTRAINTS
- "qz = 0.00256 * Kz * Kzt * Kd * V^2" with Kz = 0.90
- "F = qz * G * Cf * A"
- "unit shear v = V_diaphragm / diaphragm depth"

## EVIDENCE LEDGER
| what it establishes | value | source: file, row |
| --- | --- | --- |
| basic wind speed | 115 mph | wind_inputs.csv row 4 |
| Kd | 0.85 | wind_inputs.csv row 7 |
| G | 0.85 | wind_inputs.csv row 9 |
| Cf | 0.9 | wind_inputs.csv row 10 |
| diaphragm span and depth | 80 ft span, 120 ft depth | design_basis.md |

## METHOD
1. Compute qz with the velocity pressure equation.
2. Compute the tributary wall area and F.
3. Divide F by the diaphragm depth for the unit shear.

## CHECKS BEFORE DELIVERY
- Recompute qz and F with python and compare with the numbers written.
- Confirm both deliverable paths exist and the CSV has a header.

## GAPS AND ASSUMPTIONS
- None: every input is in the folder.
"""

REPORT = f"""# Wind design calculation - roof diaphragm

Every input below is cited to /app/files/wind_inputs.csv by row, per the design
basis in /app/files/design_basis.md.

| quantity | value | source |
| --- | --- | --- |
| basic wind speed V | {V:.0f} mph | wind_inputs.csv row 4 |
| topographic factor Kzt | {KZT:.2f} | wind_inputs.csv row 6 |
| directionality factor Kd | {KD:.2f} | wind_inputs.csv row 7 |
| velocity pressure coefficient | 0.00256 | wind_inputs.csv row 8 |
| gust effect factor G | {G:.2f} | wind_inputs.csv row 9 |
| force coefficient Cf | {CF:.2f} | wind_inputs.csv row 10 |
| Kz at 24 ft, Exposure C | {KZ:.2f} | design basis, ASCE 7-16 table |

Velocity pressure:

qz = 0.00256 * Kz * Kzt * Kd * V^2 = 0.00256 * {KZ:.2f} * {KZT:.2f} * {KD:.2f} * {V:.0f}^2 = {QZ:.2f} psf

Tributary wall area (long face 120 ft x 24 ft mean roof height):

A = {LENGTH:.0f} ft * {HEIGHT:.0f} ft = {AREA:.0f} sf

Total diaphragm shear:

F = qz * G * Cf * A = {QZ:.2f} * {G:.2f} * {CF:.2f} * {AREA:.0f} = {F:.1f} lb

Unit shear across the 120 ft shear wall line:

v = {F:.1f} lb / {DEPTH:.0f} ft = {V_SHEAR:.1f} plf
"""

CSV = "direction,total_shear_lb,unit_shear_plf\nlongitudinal,%.1f,%.1f\n" % (F, V_SHEAR)


def message_for(body):
    """Returns one scripted chat-completion reply for the request body."""
    messages = body.get("messages") or []
    system = str(messages[0].get("content", "")) if messages else ""
    assistant_turns = sum(1 for m in messages if m.get("role") == "assistant")
    if "This first step is planning only" in system:
        return {"content": PLAN}
    if "This step is review only" in system:
        return {"content": "PASS"}
    if assistant_turns == 0:
        return {
            "content": None,
            "tool_calls": [
                _call("bash", {"command": "cat /app/files/wind_inputs.csv"}),
            ],
        }
    if assistant_turns == 1:
        return {
            "content": None,
            "tool_calls": [
                _call("write_file", {"path": "/app/out/wind_report.md", "content": REPORT}),
                _call("write_file", {"path": "/app/out/diaphragm_shear.csv", "content": CSV}),
            ],
        }
    return {
        "content": (
            "Delivered /app/out/wind_report.md and /app/out/diaphragm_shear.csv. "
            f"qz = {QZ:.2f} psf, total diaphragm shear {F:.1f} lb, unit shear "
            f"{V_SHEAR:.1f} plf."
        )
    }


def _call(name, arguments):
    return {
        "id": f"call_{name}",
        "type": "function",
        "function": {"name": name, "arguments": json.dumps(arguments)},
    }


class Handler(BaseHTTPRequestHandler):
    def do_POST(self):
        length = int(self.headers.get("Content-Length", "0"))
        body = json.loads(self.rfile.read(length) or b"{}")
        reply = message_for(body)
        payload = {
            "id": "stub-1",
            "object": "chat.completion",
            "created": 0,
            "model": body.get("model", "stub"),
            "choices": [{
                "index": 0,
                "message": {
                    "role": "assistant",
                    "content": reply.get("content"),
                    **({"tool_calls": reply["tool_calls"]} if reply.get("tool_calls") else {}),
                },
                "finish_reason": "tool_calls" if reply.get("tool_calls") else "stop",
            }],
            "usage": {"prompt_tokens": 500, "completion_tokens": 100, "total_tokens": 600},
        }
        data = json.dumps(payload).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *args):
        pass


if __name__ == "__main__":
    port = int(sys.argv[1]) if len(sys.argv) > 1 else 8111
    ThreadingHTTPServer(("127.0.0.1", port), Handler).serve_forever()
