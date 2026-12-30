# Copyright 2026 Nanda Kishor Bollineni
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

"""ple-crosscheck: a harness that grounds every number before it writes it down.

Four stages run per task:

1. **Inventory** (no model): a script walks the project folder and records what
   is there - drawing sheets, specification packages, geotechnical logs,
   spreadsheets, IFC models - with page and sheet counts, so the agent starts
   from the folder instead of guessing at it.
2. **Survey** (read-only model role): turns the task statement and the
   inventory into a work order plus an evidence ledger that ties every value it
   will use to a named source file and page.
3. **Build** (tool-using model role): does the engineering, computes with code,
   writes each deliverable where the task asks for it, and is told to record
   what it could not ground instead of inventing a value.
4. **Machine check, then review** (deterministic script, then a read-only model
   role): the script proves the deliverables exist, parse, and contain the
   numbers the summary claims; the reviewer opens them and lists gaps, which
   are repaired while time remains.

The final message states what was delivered, what was verified by which check,
and what stayed unresolved. Nothing is reported as done that the harness did not
open again after writing.
"""

from __future__ import annotations

import asyncio
import json
import os
import re
from typing import Any

import openai
import taskbridge

MODEL = os.environ.get("MODEL_NAME", "unknown")
MAX_OUTPUT_TOKENS = int(os.environ.get("MAX_OUTPUT_TOKENS", "32000"))
TOOL_RESULT_CHARS = int(os.environ.get("TOOL_RESULT_CHARS", "20000"))
MAX_FIX_ROUNDS = int(os.environ.get("MAX_FIX_ROUNDS", "2"))
# Total prompt tokens the run may spend before it stops repairing and closes
# out. 0 disables the budget.
TOKEN_BUDGET = int(os.environ.get("TOKEN_BUDGET", "0"))

# The model's highest reasoning level: max for Claude, GLM, GPT-6 and
# DeepSeek-V4, high for the others (Gemini refuses max). REASONING_EFFORT
# overrides it, and a provider that rejects the parameter is retried without it.
MAX_EFFORT_MODELS = ("claude", "glm", "gpt-6", "deepseek-v4")
EFFORT = os.environ.get("REASONING_EFFORT") or (
    "max" if any(m in MODEL.lower() for m in MAX_EFFORT_MODELS) else "high"
)
# How to word the optional parameters. A provider that refuses one of them is
# retried with the next style, so the same harness runs on the competition
# gateway and on a local endpoint.
STYLES = (
    {"reasoning_effort": EFFORT, "max_completion_tokens": MAX_OUTPUT_TOKENS},
    {"max_completion_tokens": MAX_OUTPUT_TOKENS},
    {"max_tokens": MAX_OUTPUT_TOKENS},
    {},
)
PARAM_STYLE = 0
# Prompt tokens spent so far, against TOKEN_BUDGET.
SPENT = {"prompt": 0, "output": 0}
UNSUPPORTED = re.compile(
    r"reasoning_effort|max_completion_tokens|max_tokens|unknown|unexpected"
    r"|unsupported|extra fields|not supported",
    re.I,
)

# A fix round wraps up this long before the time limit, and a wrap-up call may
# take as long.
WRAP_UP_SEC = 240
# A stage starts only with at least this much time left before its own wrap-up.
MIN_STEP_SEC = 150
RETRY_WAITS = (5, 15, 30, 60, 120)
MAX_NUDGES = 3
CUT_KEEP = 1200
# Shares of the task's total time.
SURVEY_SHARE = 0.15
BUILD_LEFT = 0.25
REVIEW_LEFT = 0.12

CONTEXT_FULL = re.compile(
    r"context.?(length|window)|prompt is too long|maximum prompt length"
    r"|exceed[^.]{0,40}(token|context)",
    re.I,
)

WRAP_UP = {
    "role": "user",
    "content": "Time is up for this step. Stop and reply with your answer.",
}

# The evaluator sets OPENAI_BASE_URL and OPENAI_API_KEY for every model, so the
# SDK needs no arguments. Calls are non-streaming and a max-effort answer can
# take many minutes, so the timeout matches the egress proxy's idle limit. The
# client is built on first use so importing this module (a static check, a
# local tool) never needs a key.
CLIENT = {"sdk": None}


def client():
    """Returns the shared OpenAI client, building it on first use."""
    if CLIENT["sdk"] is None:
        CLIENT["sdk"] = openai.AsyncOpenAI(
            api_key=os.environ.get("OPENAI_API_KEY")
            or os.environ.get("MODEL_API_KEY")
            or "no-key-needed-yet",
            max_retries=4,
            timeout=1800,
        )
    return CLIENT["sdk"]

PREAMBLE = """You are a licensed-review-track engineer doing a real paid job in a Linux container with no internet \
access. Your tools act inside the container and bash starts in {workdir}.

How this job is judged: an automated checker and an expert reviewer read only the files the task names as \
deliverables, plus your final message. Nothing else you do is seen. A wrong number is worse than a stated gap: \
numbers that are read from a source, computed by code, and cited are worth more than numbers that look plausible.

Rules that are not negotiable:
- Compute with code. Never do arithmetic, unit conversion, or table look-ups in your head.
- Every number in a deliverable comes from a named source (file and page, sheet, row, or drawing sheet) or from a \
calculation over such sources. Record the source next to the number where the format allows it.
- Never invent a value the folder does not contain. If an input is missing or two sources disagree, put \
"UNRESOLVED: <what is missing and what it blocks>" in the deliverable and say it in your final message.
- Write files with the tools, then open them again to check what actually landed on disk."""

SURVEYOR = PREAMBLE + """

This first step is planning only: you build the work order and the evidence base. You may read anything, but do not \
create or change any file.

Reply in exactly this shape and nothing else:

## DELIVERABLES
- <absolute path> | <format the task asks for> | <what it must contain>

## BINDING CONSTRAINTS
- <each requirement, limit, code clause or acceptance criterion the task states, quoted or closely paraphrased>

## EVIDENCE LEDGER
| what it establishes | value (with unit) | source: file, page/sheet/row |
| --- | --- | --- |
| ... | ... | ... |

## METHOD
1. <the calculation or drafting path, step by step, naming the tool or code you will use>

## CHECKS BEFORE DELIVERY
- <the specific thing you will verify, and how>

## GAPS AND ASSUMPTIONS
- <what the folder does not give you, and the assumption you would make, or UNRESOLVED if it cannot be assumed>

Open the source documents that matter before you fill the ledger. A ledger row whose source you did not open is a \
defect."""

BUILDER = PREAMBLE + """

A work order and evidence ledger for this task follow the task statement. Use them, and correct them where the files \
show they are wrong.

Work in this order: confirm the inputs the ledger names, do the engineering with code, write each deliverable at the \
exact path and format the task asks for, then re-open every deliverable and check it against the task statement and \
the checks in the work order. Deliverables that the task asks for in Word, Excel, IFC or PDF must be produced in that \
format, not as plain text with the right name.

If a deliverable bundles several files (a zip, an archive, a workbook with many sheets), write a complete first \
version with every required part present as early as you can, then improve it in place: a partial package that \
exists and parses earns more than a perfect one that never lands. When you are done, reply without calling a tool: a \
short summary of each deliverable with its path, the key results with their sources, and anything you could not \
resolve."""

REVIEWER = PREAMBLE + """

This step is review only: do not create or change any file.

You get the task statement, the work order, the harness's machine-check report, and the engineer's summary. Open \
every deliverable and check it against the task statement: the path, the format, every part the task asks for, and \
the key numbers recomputed from the sources the ledger names.

Reply with the single word PASS if everything holds. Otherwise reply with a numbered list of gaps, each specific \
enough to fix ("the seismic base shear on sheet 3 uses R=8 where the design basis states R=6"), most important \
first."""


def tool(name: str, description: str, **params: str) -> dict[str, Any]:
  """Builds an OpenAI function-tool definition.

  Args:
    name: Tool function name.
    description: Human-readable description shown to the model.
    **params: Parameter names mapped to their JSON Schema type strings.

  Returns:
    An OpenAI function-tool specification dictionary.
  """
  return {
      "type": "function",
      "function": {
          "name": name,
          "description": description,
          "parameters": {
              "type": "object",
              "properties": {k: {"type": v} for k, v in params.items()},
              "required": list(params),
          },
      },
  }


TOOLS = [
    tool(
        "bash",
        "Run a bash command in the task container (default 180 s limit) and"
        " return its exit code and output. Starts in the work directory.",
        command="string",
        timeout_sec="integer",
    ),
    tool(
        "read_file",
        "Read a file. Text comes back as text; for a PDF, spreadsheet, Word"
        " file or IFC model use bash (pdftotext, python) instead.",
        path="string",
    ),
    tool(
        "write_file",
        "Create or overwrite a file with the given text content; parent"
        " folders are created.",
        path="string",
        content="string",
    ),
    tool(
        "edit_file",
        "Replace the first occurrence of old_text with new_text in a text"
        " file.",
        path="string",
        old_text="string",
        new_text="string",
    ),
]
READ_ONLY = TOOLS[:2]
MCP_TOOLS = [
    tool(
        "mcp_tools",
        "List the project-application tools this task offers (documents,"
        " spreadsheets, email, CAD), optionally filtered by a search term.",
        query="string",
    ),
    tool(
        "mcp_call",
        "Call one of the task's project-application tools by name with a JSON"
        " object of arguments.",
        tool="string",
        arguments="string",
    ),
]


class MCPServer(taskbridge.MCPClient):
  """A task MCP server and the tools it advertises."""

  def __init__(self, session: taskbridge.Session, spec: dict[str, Any]):
    super().__init__(session, spec["url"], client="ple-crosscheck")
    self.name = spec["name"]
    self.tools: list[dict[str, Any]] = []

  async def start(self) -> None:
    """Initializes the MCP session and fetches its tool list."""
    await self.initialize()
    self.tools = await self.list_tools()

  async def call(self, name: str, arguments: dict[str, Any]) -> str:
    """Calls a tool and renders its content as text.

    Args:
      name: Unprefixed tool name on this server.
      arguments: Tool arguments.

    Returns:
      The tool's text output, prefixed with `error: ` when the server marks it
      as an error.
    """
    result = await self.call_tool(name, arguments)
    parts = []
    content = (
        result.get("content") if isinstance(result.get("content"), list) else []
    )
    for item in content:
      kind = item.get("type") if isinstance(item, dict) else None
      if kind == "text":
        parts.append(str(item.get("text", "")))
      else:
        parts.append(json.dumps(item)[:TOOL_RESULT_CHARS])
    if not parts and result.get("structuredContent") is not None:
      parts.append(json.dumps(result["structuredContent"]))
    text = "\n".join(parts) or "(no content)"
    return f"error: {text}" if result.get("isError") else text


def clip(text: str) -> str:
  """Truncates `text` in the middle when it exceeds `TOOL_RESULT_CHARS`."""
  if len(text) <= TOOL_RESULT_CHARS:
    return text
  half = TOOL_RESULT_CHARS // 2
  return (
      f"{text[:half]}\n[... {len(text) - TOOL_RESULT_CHARS} characters cut"
      f" ...]\n{text[-half:]}"
  )


def marked(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
  """Returns the messages to send, marking cache breakpoints for Claude."""
  if "claude" not in MODEL.lower():
    return messages
  out = list(messages)
  for i in {0, len(out) - 1}:
    m, content = out[i], out[i].get("content")
    if isinstance(content, str) and content:
      out[i] = {
          **m,
          "content": [{
              "type": "text",
              "text": content,
              "cache_control": {"type": "ephemeral"},
          }],
      }
    else:
      out[i] = {**m, "cache_control": {"type": "ephemeral"}}
  return out


async def ask(session, messages, tools, timeout, tool_choice="auto"):
  """Calls the model, stepping down optional parameters a provider refuses."""
  global PARAM_STYLE
  while True:
    kwargs = {
        "model": MODEL,
        "messages": marked(messages),
        "tools": tools,
        "tool_choice": tool_choice,
        **STYLES[PARAM_STYLE],
    }
    try:
      return await asyncio.wait_for(
          client().chat.completions.create(**kwargs), timeout
      )
    except openai.BadRequestError as exc:
      if PARAM_STYLE < len(STYLES) - 1 and UNSUPPORTED.search(str(exc)):
        PARAM_STYLE += 1
        await session.log(
            f"model rejected a parameter ({str(exc)[:120]}); style"
            f" {PARAM_STYLE}"
        )
        continue
      raise


async def recover(session, messages, exc, waits, until) -> bool:
  """Decides whether to retry a failed model call, shortening context if full."""
  status = getattr(exc, "status_code", None)
  if status == 400 and CONTEXT_FULL.search(str(exc)):
    return await shorten(session, messages)
  wait = next(waits, None)
  if wait is None or not (
      status is None or status in (408, 409, 429) or status >= 500
  ):
    return False
  left = session.time_left()
  if left is not None and left > until:
    wait = min(wait, max(1, left - until))
  await session.log(f"model call failed ({str(exc)[:160]}); again in {wait:.0f} s")
  await asyncio.sleep(wait)
  return True


async def shorten(session, messages) -> bool:
  """Truncates the older half of long tool results to `CUT_KEEP` characters."""
  long = [
      n
      for n, m in enumerate(messages)
      if m.get("role") == "tool" and len(str(m.get("content", ""))) > 2 * CUT_KEEP
  ]
  if not long:
    return False
  cut = long[: max(1, len(long) // 2)]
  for n in cut:
    messages[n]["content"] = (
        str(messages[n]["content"])[:CUT_KEEP]
        + "\n[... cut to save context; run the tool again if needed]"
    )
  await session.log(f"context full: cut {len(cut)} old tool results")
  return True


async def run_tool(session, mcp, fn) -> str:
  """Runs one tool call in the task container and returns its output."""
  name = fn["name"]
  try:
    args = json.loads(fn["arguments"] or "{}")
    if not isinstance(args, dict):
      raise TypeError("not a JSON object")
    fn["arguments"] = json.dumps(args, allow_nan=False)
  except (TypeError, ValueError) as exc:
    fn["arguments"] = "{}"
    return f"error: the arguments are not a JSON object ({exc}); send it again"
  try:
    if name == "bash":
      timeout = int(args.get("timeout_sec") or 180)
      result = await session.exec(args["command"], timeout_sec=timeout)
      out = f"exit code {result['exit_code']}\n{result['output']}"
      if result.get("timed_out"):
        out += "\n[the command hit its time limit]"
      return clip(out)
    if name == "read_file":
      return clip((await session.read_file(args["path"])).decode("utf-8", "replace"))
    if name == "write_file":
      size = await session.write_file(args["path"], args["content"])
      return f"wrote {size} bytes to {args['path']}"
    if name == "edit_file":
      path = args["path"]
      text = (await session.read_file(path)).decode("utf-8", "replace")
      old, new = args["old_text"], args["new_text"]
      if old not in text:
        return f"error: that text is not in {path}"
      await session.write_file(path, text.replace(old, new, 1))
      return f"edited {path}"
    if name == "mcp_tools":
      return clip(find_mcp(mcp, str(args.get("query", ""))))
    if name == "mcp_call":
      target = str(args.get("tool", ""))
      if target not in mcp:
        return f"error: no tool named {target!r}; use mcp_tools"
      server, spec = mcp[target]
      payload = args.get("arguments") or {}
      payload = json.loads(payload) if isinstance(payload, str) else payload
      return clip(await server.call(spec["name"], payload))
    return f"error: there is no tool named {name}"
  except (taskbridge.TaskError, KeyError, TypeError, ValueError, OSError) as exc:
    return f"error: {type(exc).__name__}: {exc}"
  except Exception as exc:  # noqa: BLE001 - a tool fault must not end the task
    return f"error: {type(exc).__name__}: {exc}"


def find_mcp(mcp, query: str) -> str:
  """Lists the task's MCP tools, filtered by a substring when given."""
  rows = []
  for name, (server, spec) in sorted(mcp.items()):
    blob = f"{name} {spec.get('description', '')}".lower()
    if query and query.lower() not in blob:
      continue
    rows.append(
        f"- {name} (server {server.name}): {str(spec.get('description', ''))[:200]}"
        f"\n  parameters: {json.dumps(spec.get('inputSchema', {}))[:600]}"
    )
  if not rows:
    return "no matching tools; call mcp_tools with an empty query to list them"
  return "\n".join(rows[:40])


async def connect_mcp(session) -> tuple[dict[str, Any], str]:
  """Connects to the task's MCP servers and describes their tools."""
  mcp: dict[str, Any] = {}
  for spec in session.mcp_servers:
    server = MCPServer(session, spec)
    try:
      await server.start()
    except Exception as exc:  # noqa: BLE001 - a dead server must not stop us
      await session.log(f"MCP server {spec.get('name')} unavailable: {exc}")
      continue
    for t in server.tools:
      name = re.sub(r"[^A-Za-z0-9_]", "_", str(t.get("name", "")))[:60]
      if name and name not in mcp:
        mcp[name] = (server, t)
    await session.log(f"MCP server {server.name}: {len(server.tools)} tools")
  if not mcp:
    return mcp, ""
  listing = ", ".join(sorted(mcp)[:120])
  return mcp, (
      "\n\nThis task also serves project applications as tools (documents,"
      " spreadsheets, email, CAD and so on). Their names: " + listing +
      ". Use mcp_tools to read a tool's parameters and mcp_call to use it."
  )


INVENTORY = r'''
import json, os, re, subprocess, sys, zipfile

root = sys.argv[1] if len(sys.argv) > 1 else "/app"
SKIP = {".git", "node_modules", "__pycache__", ".venv", "venv", ".cache", ".mypy_cache"}
files = []
for dirpath, dirnames, filenames in os.walk(root):
    dirnames[:] = sorted(d for d in dirnames if d not in SKIP)
    for fn in sorted(filenames):
        p = os.path.join(dirpath, fn)
        try:
            st = os.stat(p)
        except OSError:
            continue
        if os.path.islink(p):
            continue
        files.append((p, st.st_size))
    if len(files) > 1500:
        break

def run(cmd):
    try:
        out = subprocess.run(cmd, capture_output=True, text=True, timeout=45)
        return out.stdout
    except Exception:
        return ""

def text_of(p, n=400):
    try:
        with open(p, "r", errors="replace") as f:
            return f.read(n).replace("\n", " ").strip()
    except Exception:
        return ""

def detail(p, size, ext):
    d = {}
    if ext == ".pdf":
        info = run(["pdfinfo", p])
        m = re.search(r"Pages:\s+(\d+)", info)
        if m:
            d["pages"] = int(m.group(1))
        first = run(["pdftotext", "-f", "1", "-l", "1", p, "-"])
        if first:
            d["page1"] = re.sub(r"\s+", " ", first)[:400]
    elif ext in (".xlsx", ".xlsm"):
        try:
            with zipfile.ZipFile(p) as z:
                wb = z.read("xl/workbook.xml").decode("utf-8", "replace")
                d["sheets"] = re.findall(r'name="([^"]+)"', wb)[:30]
        except Exception as exc:
            d["error"] = str(exc)[:80]
    elif ext == ".docx":
        try:
            with zipfile.ZipFile(p) as z:
                xml = z.read("word/document.xml").decode("utf-8", "replace")
                text = re.sub(r"<[^>]+>", " ", xml)
                text = re.sub(r"\s+", " ", text).strip()
                d["words"] = len(text.split())
                d["start"] = text[:300]
        except Exception as exc:
            d["error"] = str(exc)[:80]
    elif ext in (".csv", ".tsv"):
        try:
            with open(p, errors="replace") as f:
                head = [next(f) for _ in range(3)]
                rows = 3 + sum(1 for _ in f)
            d["rows"] = rows
            d["header"] = [h.strip()[:40] for h in head[0].rstrip("\n").split(",")[:14]]
        except Exception as exc:
            d["error"] = str(exc)[:80]
    elif ext == ".ifc":
        counts, first = {}, ""
        try:
            with open(p, errors="replace") as f:
                for line in f:
                    if line.startswith("ISO-10303") and not first:
                        first = line.strip()[:120]
                    m = re.match(r"#\d+\s*=\s*([A-Z0-9_]+)\(", line)
                    if m:
                        counts[m.group(1)] = counts.get(m.group(1), 0) + 1
            d["header"] = first
            d["entities"] = dict(sorted(counts.items(), key=lambda kv: -kv[1])[:10])
            d["entity_total"] = sum(counts.values())
        except Exception as exc:
            d["error"] = str(exc)[:80]
    elif ext in (".zip",):
        try:
            with zipfile.ZipFile(p) as z:
                d["entries"] = z.namelist()[:25]
        except Exception as exc:
            d["error"] = str(exc)[:80]
    elif ext in (".json", ".yaml", ".yml", ".md", ".txt", ".py", ".toml", ".ini", ".dxf", ".log"):
        if size < 40000:
            d["start"] = text_of(p, 400)
    return d

order = {".pdf": 0, ".xlsx": 1, ".xlsm": 1, ".docx": 2, ".ifc": 3, ".csv": 4, ".tsv": 4,
         ".json": 5, ".yaml": 5, ".yml": 5, ".md": 6, ".txt": 6, ".dxf": 7, ".zip": 7}
entries = []
for p, size in files:
    ext = os.path.splitext(p)[1].lower()
    entries.append({"path": p, "size": size, "ext": ext, "detail": detail(p, size, ext)})
entries.sort(key=lambda e: (order.get(e["ext"], 9), -e["size"]))
payload = {"root": root, "file_count": len(files), "files": entries[:220]}
with open("/tmp/ple_inventory.json", "w") as f:
    json.dump(payload, f)

lines = [f"{len(files)} files under {root} (largest and most task-relevant first):"]
for e in entries[:120]:
    d = e["detail"]
    extra = ""
    if d.get("pages"):
        extra += f" pages={d['pages']}"
    if d.get("sheets"):
        extra += f" sheets={d['sheets']}"
    if d.get("rows"):
        extra += f" rows={d['rows']} header={d.get('header')}"
    if d.get("entity_total"):
        extra += f" ifc_entities={d['entity_total']} {d.get('entities')}"
    if d.get("words"):
        extra += f" words={d['words']}"
    if d.get("entries"):
        extra += f" zip={d['entries'][:8]}"
    line = f"- {e['path']} ({e['size']} B){extra}"
    if d.get("page1"):
        line += f"\n    page1: {d['page1'][:220]}"
    elif d.get("start"):
        line += f"\n    starts: {d['start'][:220]}"
    lines.append(line)
text = "\n".join(lines)
print(text[:9000])
'''


CHECK = r'''
import json, os, re, sys, zipfile

spec_path = sys.argv[1] if len(sys.argv) > 1 else "/tmp/ple_spec.json"
with open(spec_path) as f:
    spec = json.load(f)
workdir = spec.get("workdir", "/app")
problems, notes, excerpts = [], [], []

def read_text(path, limit=6000):
    ext = os.path.splitext(path)[1].lower()
    if ext in (".xlsx", ".xlsm"):
        try:
            import openpyxl
            wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
            out = []
            for ws in wb.worksheets[:4]:
                out.append(f"[sheet {ws.title}]")
                for row in ws.iter_rows(max_row=15, values_only=True):
                    out.append(" | ".join("" if c is None else str(c) for c in row))
            return "\n".join(out)[:limit]
        except Exception as exc:
            return f"[xlsx not readable as workbook: {exc}]"
    if ext == ".docx":
        try:
            with zipfile.ZipFile(path) as z:
                xml = z.read("word/document.xml").decode("utf-8", "replace")
            text = re.sub(r"</w:p>", "\n", xml)
            text = re.sub(r"<[^>]+>", "", text)
            return re.sub(r"\n{3,}", "\n\n", text)[:limit]
        except Exception as exc:
            return f"[docx not readable: {exc}]"
    if ext == ".zip":
        out = []
        try:
            import zipfile as _zf
            with _zf.ZipFile(path) as z:
                for name in [n for n in z.namelist() if not n.endswith("/")][:8]:
                    data = z.read(name)
                    out.append(f"[{name}] {len(data)} bytes")
                    low = name.lower()
                    if low.endswith((".xlsx", ".xlsm")):
                        try:
                            import io
                            import openpyxl
                            wb = openpyxl.load_workbook(io.BytesIO(data), read_only=True, data_only=True)
                            for ws in wb.worksheets[:9]:
                                rows = list(ws.iter_rows(max_row=4, values_only=True))
                                out.append(f"  sheet {ws.title}: " + " | ".join(
                                    ",".join("" if c is None else str(c) for c in row) for row in rows)[:400])
                        except Exception as exc:
                            out.append(f"  xlsx not readable: {exc}")
                    elif low.endswith((".docx", ".txt", ".md", ".csv", ".json", ".xml")):
                        text = re.sub(rb"<[^>]+>", b" ", data).decode("utf-8", "replace")
                        out.append("  " + re.sub(r"\s+", " ", text)[:300])
        except Exception as exc:
            out.append(f"[zip not readable: {exc}]")
        return "\n".join(out)[:limit]
    if ext == ".pdf":
        try:
            import subprocess
            out = subprocess.run(["pdftotext", "-l", "4", path, "-"],
                                 capture_output=True, text=True, timeout=60)
            return out.stdout[:limit]
        except Exception as exc:
            return f"[pdf not readable: {exc}]"
    try:
        with open(path, errors="replace") as f:
            return f.read(limit)
    except Exception as exc:
        return f"[not readable: {exc}]"

def shape_ok(path, ext):
    if ext == ".json":
        try:
            json.load(open(path)); return True, "json parses"
        except Exception as exc:
            return False, f"json does not parse: {exc}"
    if ext in (".xlsx", ".xlsm", ".docx", ".pptx"):
        try:
            with zipfile.ZipFile(path) as z:
                bad = z.testzip()
            return (bad is None), ("zip container ok" if bad is None else f"corrupt member {bad}")
        except Exception as exc:
            return False, f"not an Office container: {exc}"
    if ext == ".csv":
        try:
            with open(path, errors="replace") as f:
                n = sum(1 for _ in f)
            return n > 1, f"{n} rows"
        except Exception as exc:
            return False, f"csv not readable: {exc}"
    if ext == ".ifc":
        try:
            with open(path, errors="replace") as f:
                head = f.read(400)
            return ("ISO-10303" in head), ("IFC header present" if "ISO-10303" in head else "no ISO-10303 header")
        except Exception as exc:
            return False, f"ifc not readable: {exc}"
    if ext == ".zip":
        try:
            with zipfile.ZipFile(path) as z:
                bad = z.testzip()
                names = [n for n in z.namelist() if not n.endswith("/")]
                empty = [n for n in names if z.getinfo(n).file_size == 0]
            if bad is not None:
                return False, f"corrupt member {bad}"
            note = f"{len(names)} entries: {', '.join(names[:12])}"
            if empty:
                note += f"; empty entries: {', '.join(empty[:6])}"
            return True, note
        except Exception as exc:
            return False, f"zip not readable: {exc}"
    return (os.path.getsize(path) > 0), f"{os.path.getsize(path)} bytes"

all_text = []
for d in spec.get("deliverables", []):
    path = d.get("path", "")
    ext = os.path.splitext(path)[1].lower()
    label = path
    if not os.path.lexists(path) and path.startswith("/app"):
        alt = os.path.join(workdir, path[5:]) if path.startswith("/app/") else workdir
        if os.path.lexists(alt):
            notes.append(f"{label}: found at {alt} (task root is {workdir})")
            path = alt
    if not os.path.lexists(path):
        problems.append(f"MISSING {label} (the task asks for this file)")
        continue
    if os.path.islink(path):
        problems.append(f"SYMLINK {label} (deliverables must be real files)")
        continue
    if not os.path.isfile(path):
        problems.append(f"NOT A FILE {label}")
        continue
    size = os.path.getsize(path)
    if size == 0:
        problems.append(f"EMPTY {label}")
        continue
    ok, why = shape_ok(path, ext)
    if not ok:
        problems.append(f"BAD FORMAT {label}: {why}")
    text = read_text(path)
    all_text.append(text)
    low = text.lower()
    for token in d.get("must_contain", []):
        if token and token.lower() not in low:
            problems.append(f"MISSING CONTENT {label}: does not mention {token!r}")
    notes.append(f"{label}: {size} bytes, {why}")
    excerpts.append(f"===== {label} ({size} bytes) =====\n{text}")

blob = "\n".join(all_text).lower()
summary = spec.get("final_message", "")
missing_numbers = []
for num in re.findall(r"-?\d+(?:\.\d+)?", summary):
    if len(num.replace("-", "").replace(".", "")) < 3:
        continue
    if num not in blob and num.rstrip("0").rstrip(".") not in blob:
        missing_numbers.append(num)
if missing_numbers:
    notes.append("numbers in the summary that no deliverable contains: "
                 + ", ".join(sorted(set(missing_numbers))[:12]))

report = ["MACHINE CHECKS (run by the harness after the files were written)"]
report += [f"- {n}" for n in notes]
report += [f"- PROBLEM: {p}" for p in problems]
report.append(f"- verdict: {'PASS' if not problems else str(len(problems)) + ' problem(s)'}")
open("/tmp/ple_checks.txt", "w").write("\n".join(report) + "\n")
open("/tmp/ple_excerpts.txt", "w").write("\n".join(excerpts)[:60000])
print("\n".join(report))
'''


async def sh(session, command: str, timeout_sec: int = 300) -> str:
  """Runs a command in the task container and returns its combined output."""
  try:
    result = await session.exec(command, timeout_sec=timeout_sec)
    return str(result.get("output", ""))
  except taskbridge.TaskError as exc:
    return f"error: {exc}"


async def run_python(session, path: str, *args: str, timeout_sec: int = 300):
  """Runs a Python script in the task container with python3, else python."""
  for exe in ("python3", "python"):
    out = await sh(
        session, f"command -v {exe} >/dev/null && {exe} {path} {' '.join(args)}",
        timeout_sec,
    )
    if out and not out.startswith("error:"):
      return out
  return ""


async def inventory(session) -> str:
  """Walks the project folder and returns a compact manifest for the model."""
  await session.write_file("/tmp/ple_inventory.py", INVENTORY)
  text = await run_python(session, "/tmp/ple_inventory.py", session.workdir, timeout_sec=420)
  if text.strip():
    return text
  listing = await sh(
      session,
      f"cd {session.workdir} && ls -la && find . -maxdepth 3 -type f | head -200",
  )
  return f"(no python in the task container; plain listing)\n{listing[:6000]}"


STOPWORDS = frozenset("""
about above after again against because before being below between could doing
down during each further having into itself more most other over same should
some such than that their them then there these they this those through under
until very were what when where which while with would your file files write
written deliverable deliverables format column columns include includes
containing contains report summary markdown
""".split())


def parse_deliverables(plan: str) -> list[dict[str, Any]]:
  """Reads the DELIVERABLES section of a work order into check entries."""
  out = []
  section = ""
  for line in plan.splitlines():
    if line.strip().startswith("##"):
      section = line.strip().lower()
      continue
    if "deliverable" in section and line.strip().startswith("-"):
      parts = [p.strip() for p in line.strip().lstrip("-").split("|")]
      if not parts or not parts[0]:
        continue
      path = parts[0].strip("` ")
      if not path.startswith("/"):
        continue
      what = parts[2] if len(parts) > 2 else (parts[1] if len(parts) > 1 else "")
      # Structured files must carry the column or field names the task named;
      # prose deliverables are judged by the reviewer, not by keyword matching.
      tokens = []
      if os.path.splitext(path)[1].lower() in (".csv", ".json", ".yaml", ".yml"):
        for word in re.findall(r"[A-Za-z][A-Za-z0-9_]{3,}", what):
          low = word.lower()
          if "_" in low or len(low) >= 6:
            if low not in STOPWORDS and low not in tokens:
              tokens.append(low)
      out.append({
          "path": path,
          "format": parts[1] if len(parts) > 1 else "",
          "must_contain": tokens[:6],
      })
  return out[:12]


async def check_deliverables(session, workdir, deliverables, summary) -> str:
  """Runs the deterministic checks and returns the report text."""
  spec = {
      "workdir": workdir,
      "deliverables": deliverables,
      "final_message": summary,
  }
  await session.write_file("/tmp/ple_spec.json", json.dumps(spec))
  await session.write_file("/tmp/ple_check.py", CHECK)
  text = await run_python(session, "/tmp/ple_check.py", "/tmp/ple_spec.json", timeout_sec=420)
  if text.strip():
    return text
  # No Python in the task container: fall back to existence and size checks.
  lines = ["MACHINE CHECKS (shell only: the container has no python)"]
  for d in deliverables:
    path = d["path"]
    out = await sh(session, f"test -f {path} && wc -c < {path} || echo MISSING")
    lines.append(f"- {path}: {out.strip()}")
  return "\n".join(lines)


async def conversation(session, system: str, prompt: str, extra: str = ""):
  """Builds the initial message list for a role."""
  return [
      {"role": "system", "content": system.format(workdir=session.workdir) + extra},
      {"role": "user", "content": prompt},
  ]


async def agent(session, mcp, messages, tools, until, final=False):
  """Runs the tool-calling loop until the model answers or the step wraps up."""
  nudges, head, waits = 0, "", iter(RETRY_WAITS)
  while True:
    left = session.time_left()
    wrap_up = left is not None and left < until
    if wrap_up and messages[-1:] != [WRAP_UP]:
      messages.append(dict(WRAP_UP))
    if left is None:
      timeout = None
    elif wrap_up:
      timeout = min(WRAP_UP_SEC, left)
    else:
      timeout = left - until
    try:
      reply = await ask(
          session, messages, tools, timeout,
          tool_choice="none" if wrap_up else "auto",
      )
    except asyncio.TimeoutError:
      if wrap_up:
        return head
      continue
    except openai.APIError as exc:
      if await recover(session, messages, exc, waits, until):
        continue
      raise
    waits = iter(RETRY_WAITS)
    if reply.usage:
      details = getattr(reply.usage, "prompt_tokens_details", None)
      SPENT["prompt"] += reply.usage.prompt_tokens or 0
      SPENT["output"] += reply.usage.completion_tokens or 0
      await session.usage(
          MODEL,
          reply.usage.prompt_tokens or 0,
          reply.usage.completion_tokens or 0,
          getattr(details, "cached_tokens", 0) or 0,
      )
    message, cut = (
        reply.choices[0].message,
        reply.choices[0].finish_reason == "length",
    )
    text = head + (message.content or "")
    if final and text:
      session.final_message = text
    turn = message.model_dump(exclude_none=True)
    if wrap_up or not message.tool_calls:
      turn.pop("tool_calls", None)
      if message.content:
        messages.append(turn)
      if wrap_up or (message.content and not cut) or nudges == MAX_NUDGES:
        return text
      nudges, head = nudges + 1, text
      messages.append({
          "role": "user",
          "content": (
              "Your reply was cut off; continue where it stopped."
              if cut
              else "Continue, and finish with your answer."
          ),
      })
      continue
    nudges, head = 0, ""
    messages.append(turn)
    for call in turn["tool_calls"]:
      await session.log(
          f"{call['function']['name']} {call['function']['arguments'][:200]}"
      )
      content = await run_tool(session, mcp, call["function"])
      messages.append(
          {"role": "tool", "tool_call_id": call["id"], "content": content}
      )
    if left is not None and session.time_left() is not None:
      messages[-1]["content"] += (
          f"\n[{int(max(0, session.time_left() - until) // 60)} minutes left"
          " for this step]"
      )


def final_report(summary: str, checks: str, unresolved: str = "") -> str:
  """Assembles the message the grader reads."""
  parts = [summary.strip() or "No summary was produced."]
  if checks.strip():
    parts.append("---\n" + checks.strip())
  if unresolved.strip():
    parts.append("---\n" + unresolved.strip())
  return "\n\n".join(parts)[:900_000]


async def solve(session) -> str:
  """Runs inventory, survey, build, machine checks, review and repair."""
  total = session.time_left()

  def until(share: float) -> float:
    return 0.0 if total is None else total * share

  def time_for(wrap_up: float) -> bool:
    left = session.time_left()
    return left is None or left - wrap_up >= MIN_STEP_SEC

  task = session.instruction
  mcp, mcp_note = await connect_mcp(session)
  tools = TOOLS + (MCP_TOOLS if mcp else [])
  files = await inventory(session)
  await session.log(f"inventory: {len(files)} chars")

  # 1. Survey: work order plus evidence ledger.
  plan = ""
  try:
    plan = await agent(
        session,
        mcp,
        await conversation(
            session,
            SURVEYOR,
            "## Task statement\n" + task + "\n\n## Project folder inventory\n" + files,
            mcp_note,
        ),
        READ_ONLY,
        until(1 - SURVEY_SHARE),
    )
  except taskbridge.Cancelled:
    return final_report(session.final_message, "Cancelled during the survey.")
  except Exception as exc:  # noqa: BLE001
    await session.log(f"survey failed: {type(exc).__name__}: {exc}")
  await session.log(f"work order: {plan[:1200]}")
  deliverables = parse_deliverables(plan)

  # 2. Build.
  work = await conversation(
      session,
      BUILDER,
      "## Task statement\n" + task + "\n\n## Work order and evidence ledger\n"
      + (plan or "(the survey did not finish; derive the deliverables from the task statement)")
      + "\n\n## Project folder inventory\n" + files,
      mcp_note,
  )
  summary = ""
  try:
    summary = await agent(session, mcp, work, tools, until(BUILD_LEFT), final=True)
  except taskbridge.Cancelled:
    return final_report(session.final_message, "Cancelled while building.")
  except Exception as exc:  # noqa: BLE001
    await session.log(f"build failed: {type(exc).__name__}: {exc}")
    summary = session.final_message

  # 3. Machine checks on what actually landed on disk.
  if not deliverables:
    deliverables = [
        {"path": p, "format": "", "must_contain": []}
        for p in dict.fromkeys(re.findall(r"/[\w./-]+\.(?:md|txt|csv|json|yaml|yml|xlsx|docx|pdf|ifc|py)", task))
    ][:12]
    if deliverables:
      await session.log(
          "work order named no deliverables; checking paths from the task"
      )
  checks = await check_deliverables(session, session.workdir, deliverables, summary)
  await session.log(f"machine checks: {checks[:800]}")

  # 4. Review and repair.
  for round_no in range(MAX_FIX_ROUNDS):
    if not time_for(until(REVIEW_LEFT)):
      break
    if TOKEN_BUDGET and SPENT["prompt"] > TOKEN_BUDGET:
      await session.log("token budget reached; skipping further review")
      break
    excerpts = ""
    try:
      excerpts = (await session.read_file("/tmp/ple_excerpts.txt")).decode(
          "utf-8", "replace"
      )[:20000]
    except (taskbridge.TaskError, OSError):
      excerpts = ""
    review_prompt = (
        "## Task statement\n" + task + "\n\n## Work order\n" + plan[:6000]
        + "\n\n## Machine-check report\n" + checks[:6000]
        + "\n\n## Deliverable excerpts\n" + excerpts
        + "\n\n## The engineer's summary\n" + (summary or "")[:6000]
    )
    try:
      verdict = await agent(
          session, mcp,
          await conversation(session, REVIEWER, review_prompt),
          READ_ONLY, until(REVIEW_LEFT),
      )
    except taskbridge.Cancelled:
      break
    except Exception as exc:  # noqa: BLE001
      await session.log(f"review failed: {type(exc).__name__}: {exc}")
      break
    await session.log(f"review {round_no + 1}: {verdict[:800]}")
    verdict_is_pass = verdict.strip("*_. \r\n\t").upper() in ("", "PASS")
    if verdict_is_pass and "PROBLEM" not in checks:
      break
    if verdict_is_pass:
      verdict = (
          "The harness's machine checks failed; fix every problem they list,"
          " then reply with the updated summary."
      )
    if not time_for(WRAP_UP_SEC):
      break
    work.append({
        "role": "user",
        "content": (
            "A reviewer and the harness's machine checks found these gaps:\n"
            f"{verdict}\n\nMachine checks:\n{checks}\n\nFix them, then reply"
            " with your updated summary."
        ),
    })
    try:
      summary = await agent(session, mcp, work, tools, WRAP_UP_SEC, final=True) or summary
    except taskbridge.Cancelled:
      break
    except Exception as exc:  # noqa: BLE001
      await session.log(f"repair failed: {type(exc).__name__}: {exc}")
      break
    checks = await check_deliverables(session, session.workdir, deliverables, summary)
    await session.log(f"re-check: {checks[:600]}")

  unresolved = ""
  if "UNRESOLVED" in (summary or "").upper():
    unresolved = (
        "Unresolved items are stated in the summary and in the deliverables;"
        " they are not guessed at."
    )
  return final_report(summary or session.final_message, checks, unresolved)


def main() -> None:
  """Serves the harness on $PORT."""
  taskbridge.run(solve)


if __name__ == "__main__":
  main()
