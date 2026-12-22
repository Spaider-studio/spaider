#!/usr/bin/env python3
"""Start SpAIder without Docker, take one statement through review, and stop it again.

Uses a home folder of its own, the real downloads, this checkout's API and a
stand-in for the language model. Needs the CLI installed and ports 7474, 7687
and 8000 free. Usage: python scripts/check_native.py [command that runs spaider]
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
COMMAND = sys.argv[1:] or ["spaider"]
STUB = """
import uvicorn
from tests.stubs.openai_stub import OpenAIStub
uvicorn.run(OpenAIStub().app, host="127.0.0.1", port=9912, log_level="warning")
"""
STATEMENT = "Priya Nair is the CEO of Zephyr."


def spaider(*arguments: str) -> str:
    print("$ spaider", *arguments, flush=True)
    started = time.monotonic()
    result = subprocess.run(
        [*COMMAND, *arguments], cwd=ROOT, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, check=False
    )
    print(result.stdout.rstrip(), f"\n({time.monotonic() - started:.0f} s)", flush=True)
    if result.returncode:
        raise SystemExit(f"spaider {arguments[0]} failed")
    return result.stdout


def check(condition: bool, what: str) -> None:
    if not condition:
        raise SystemExit(f"FAILED: {what}")
    print(f"ok: {what}", flush=True)


def main() -> None:
    os.environ["HOME"] = tempfile.mkdtemp(prefix="spaider-native-")
    os.environ["COLUMNS"] = "200"
    for name in ("SPAIDER_CONFIG", "SPAIDER_API_KEY", "SPAIDER_API_BASE", "SPAIDER_AGENT_ID"):
        os.environ.pop(name, None)
    from spaider_cli.lib import api, config, native

    stub = None
    try:
        spaider("up", "--native")
        stub = subprocess.Popen([str(native._python()), "-c", STUB], cwd=ROOT / "backend")
        native.write_settings({
            "LLM_PROVIDER": "openai", "LLM_MODEL": "gpt-4o", "LLM_API_KEY": "stub",
            "LLM_BASE_URL": "http://127.0.0.1:9912/v1", "EMBEDDING_PROVIDER": "openai",
            "EMBEDDING_MODEL": "text-embedding-3-small", "EMBEDDING_API_KEY": "stub",
            "EMBEDDING_BASE_URL": "http://127.0.0.1:9912/v1", "EMBEDDING_DIMENSIONS": "1536",
        })
        check("settings changed" in spaider("up", "--native"), "new settings restart the API")

        owner = api.bootstrap(native.settings()["SPAIDER_BOOTSTRAP_TOKEN"], "Smoke", "smoke")
        config.save(api_key=owner["api_key"])
        config.save(agent_id=api.create_agent("smoke").id)
        spaider("review", "mode", "everyone")
        spaider("ingest", STATEMENT)
        check(STATEMENT not in spaider("recall", "CEO of Zephyr"), "a statement waits for approval")
        [proposal] = json.loads(spaider("review", "list", "--json"))
        spaider("review", "accept", proposal["id"])
        check(STATEMENT in spaider("recall", "CEO of Zephyr"), "an approved statement is recalled")

        spaider("down")
        check(not native.running(), "everything has stopped")
        spaider("up", "--native")
        check(STATEMENT in spaider("recall", "CEO of Zephyr"), "it is still there after a restart")
        spaider("review", "undo", proposal["id"])
        check(STATEMENT not in spaider("recall", "CEO of Zephyr"), "an undone statement is gone")
    finally:
        if stub is not None:
            stub.terminate()
        for path in native.log_files(None):
            print(f"--- {path}")
            print("\n".join(path.read_text(errors="replace").splitlines()[-10:])[-3000:])
        subprocess.run([*COMMAND, "down"], cwd=ROOT, check=False)


if __name__ == "__main__":
    main()
