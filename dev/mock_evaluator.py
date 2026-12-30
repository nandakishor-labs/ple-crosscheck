#!/usr/bin/env python3
"""A local stand-in for the PLE evaluator, for testing the harness without Docker.

It starts the harness on a free port, connects over the serve protocol, sends a
fixture task, executes the harness's requests in a sandbox directory that plays
the role of /app, and prints what came back. This is development scaffolding, not
a substitute for the official `eval/run.py`: it does not grade anything.

    python dev/mock_evaluator.py --fixture dev/fixture_wind_diaphragm
"""

import argparse
import asyncio
import base64
import json
import os
import pathlib
import shutil
import socket
import subprocess
import sys
import time

from websockets.asyncio.client import connect

ROOT = pathlib.Path(__file__).resolve().parent.parent


def prepare(fixture: pathlib.Path, sandbox: pathlib.Path) -> str:
    """Copies the fixture into the sandbox and returns the rewritten task text."""
    if sandbox.exists():
        shutil.rmtree(sandbox)
    (sandbox / "out").mkdir(parents=True)
    src = fixture / "files"
    if src.is_dir():
        shutil.copytree(src, sandbox / "files")
    task = (fixture / "task.md").read_text()
    return task.replace("/app", str(sandbox))


async def session(ws, sandbox: pathlib.Path, task: str, budget: int) -> dict:
    """Runs one task session and returns the final message and usage."""
    await ws.send(json.dumps({
        "type": "task",
        "protocol": 1,
        "session": "local",
        "instruction": task,
        "workdir": str(sandbox),
        "limits": {
            "agent_timeout_sec": budget,
            "exec_timeout_sec": 600,
            "max_output_bytes": 100000,
            "max_write_bytes": 10000000,
        },
        "mcp_servers": [],
    }))
    final, usage, logs, calls = "", {}, [], 0
    while True:
        raw = await ws.recv()
        message = json.loads(raw)
        kind = message.get("type")
        if kind == "result":
            continue
        if kind == "log":
            logs.append(message.get("text", ""))
            print("  [log]", message.get("text", "")[:300].replace("\n", " "), flush=True)
            continue
        if kind == "usage":
            key = message.get("model", "model")
            bucket = usage.setdefault(key, {"in": 0, "out": 0})
            bucket["in"] += int(message.get("input_tokens") or 0)
            bucket["out"] += int(message.get("output_tokens") or 0)
            continue
        if kind == "done":
            final = message.get("final_message", "")
            break
        if kind == "error":
            final = f"[error] {message.get('message', '')}"
            break
        calls += 1
        reply = {"type": "result", "id": message.get("id")}
        try:
            reply.update(await handle(message, sandbox))
        except Exception as exc:  # noqa: BLE001
            reply.update({"ok": False, "error": f"{type(exc).__name__}: {exc}"})
        await ws.send(json.dumps(reply))
    return {"final": final, "usage": usage, "logs": logs, "calls": calls}


def resolve(raw: str, sandbox: pathlib.Path) -> pathlib.Path:
    """Maps a container path (which starts at /app) into the sandbox."""
    path = pathlib.Path(raw)
    if str(path).startswith("/app"):
        rest = str(path)[4:].lstrip("/")
        return sandbox / rest if rest else sandbox
    return path if path.is_absolute() else sandbox / path


async def handle(request: dict, sandbox: pathlib.Path) -> dict:
    """Carries out one harness request inside the sandbox."""
    kind = request.get("type")
    if kind == "exec":
        started = time.time()
        proc = await asyncio.create_subprocess_shell(
            request["command"],
            cwd=str(sandbox),
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT,
        )
        try:
            out, _ = await asyncio.wait_for(
                proc.communicate(), float(request.get("timeout_sec") or 120)
            )
            code = proc.returncode
            timed_out = False
        except asyncio.TimeoutError:
            proc.kill()
            out, _ = await proc.communicate()
            code, timed_out = 124, True
        text = out.decode("utf-8", "replace")
        return {
            "exit_code": code,
            "output": text[:100000],
            "truncated": len(text) > 100000,
            "timed_out": timed_out,
            "seconds": round(time.time() - started, 1),
        }
    if kind == "read_file":
        path = resolve(request["path"], sandbox)
        data = path.read_bytes()
        return {
            "ok": True,
            "content_b64": base64.b64encode(data).decode(),
            "size": len(data),
            "truncated": False,
        }
    if kind == "write_file":
        path = resolve(request["path"], sandbox)
        path.parent.mkdir(parents=True, exist_ok=True)
        data = base64.b64decode(request.get("content_b64") or "")
        with open(path, "ab" if request.get("append") else "wb") as f:
            f.write(data)
        return {"ok": True, "size": len(data)}
    if kind == "http":
        return {"ok": False, "error": "this mock has no MCP servers"}
    return {"ok": False, "error": f"unknown request {kind}"}


async def main() -> int:
    """Starts the harness, runs one fixture task, and reports the result."""
    parser = argparse.ArgumentParser()
    parser.add_argument("--fixture", default="dev/fixture_wind_diaphragm")
    parser.add_argument("--sandbox", default="/tmp/ple-mock/app")
    parser.add_argument("--port", type=int, default=8299)
    parser.add_argument("--budget", type=int, default=1800)
    parser.add_argument("--env-file", default=None)
    parser.add_argument("--out", default="/tmp/ple-mock/artifacts")
    args = parser.parse_args()

    fixture = (ROOT / args.fixture).resolve()
    sandbox = pathlib.Path(args.sandbox)
    task = prepare(fixture, sandbox)

    env = dict(os.environ)
    env.setdefault("MODEL_NAME", "stub-model")
    env.setdefault("MODEL_API", "openai-compatible/stub-model")
    env.setdefault("OPENAI_BASE_URL", "http://127.0.0.1:8111/v1")
    env.setdefault("OPENAI_API_KEY", "stub")
    env["PORT"] = str(args.port)
    if args.env_file:
        for line in pathlib.Path(args.env_file).read_text().splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                key, value = line.split("=", 1)
                env[key.strip()] = value.strip()

    server = subprocess.Popen(
        [sys.executable, str(ROOT / "serve.py")],
        cwd=str(ROOT),
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
    )
    url = f"ws://127.0.0.1:{args.port}"
    for _ in range(150):
        try:
            with socket.create_connection(("127.0.0.1", args.port), timeout=1):
                break
        except OSError:
            await asyncio.sleep(0.5)
    else:
        server.kill()
        print("harness never listened:", server.stdout.read().decode()[-3000:])
        return 1
    print(f"harness up on {url}; sandbox {sandbox}")
    try:
        async with connect(url, max_size=16 << 20, ping_interval=None) as ws:
            result = await session(ws, sandbox, task, args.budget)
    finally:
        server.kill()
        tail = server.stdout.read().decode() if server.stdout else ""
        if tail.strip():
            print("--- harness stdout ---")
            print(tail[-4000:])

    print("\n=== FINAL MESSAGE ===")
    print(result["final"][:6000])
    print("\n=== USAGE ===")
    print(json.dumps(result["usage"], indent=2))
    print(f"requests served: {result['calls']}")

    out = pathlib.Path(args.out)
    if out.exists():
        shutil.rmtree(out)
    out.mkdir(parents=True)
    (out / "final_message.md").write_text(result["final"])
    files = out / "files"
    for path in sorted(sandbox.rglob("*")):
        if path.is_file():
            rel = path.relative_to(sandbox)
            target = files / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(path, target)
    print(f"artifacts copied to {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
