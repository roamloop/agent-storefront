"""Opt-in macOS/Linux pseudo-terminal smoke for the local command on an operator-supplied store."""

from __future__ import annotations

import argparse
import json
import os
import select
import subprocess
import time
from pathlib import Path

from evidence import store_origin, terminal_record

from agent_storefront import __version__
from agent_storefront.transport import utc


def run(out, store):
    args = ["uvx", "--from", ".", "agent-storefront", "mount", store_origin(store)]
    master, slave = os.openpty()
    now = utc()
    start = time.perf_counter()
    ready = b"Ctrl-D exits."
    transcript = bytearray()
    try:
        with subprocess.Popen(args, stdin=slave, stdout=subprocess.PIPE, stderr=slave) as child:
            try:
                while ready not in transcript and child.poll() is None:
                    if time.perf_counter() - start > 120:
                        raise TimeoutError("The sample did not finish")
                    if select.select([master], [], [], 0.25)[0]:
                        transcript.extend(os.read(master, 8192))
                elapsed = round((time.perf_counter() - start) * 1000)
                os.write(master, b"\x04")
                stdout, _ = child.communicate(timeout=8)
            finally:
                if child.poll() is None:
                    child.terminate()
        assert not child.returncode and stdout == b""
    finally:
        os.close(slave)
        os.close(master)
    display = bytes(transcript).replace(b"\r\n", b"\n").decode()
    # Ignore any installer diagnostics that could include local build paths.
    display = display[display.index(f"Agent Storefront {__version__}") :].strip()
    result = {
        "utc": now,
        "command": args,
        "tty": True,
        "stdout_bytes": len(stdout),
        "through_sample_ms": elapsed,
        "stderr": display,
        "exit_code": child.returncode,
    }
    result = terminal_record(result)
    out.write_text(json.dumps(result, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    assert ready.decode() in display
    assert "in stock" in display and "SKU " in display
    print(result["sku_lines"], "SKUs shown in", elapsed, "ms")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--live", action="store_true", required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--store", required=True, help="Your authorized HTTPS store origin")
    args = parser.parse_args()
    run(args.out, args.store)
