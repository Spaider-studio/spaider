#!/usr/bin/env python3
"""Start SpAIder without Docker, take one statement through review, and stop it again.

Uses a home folder of its own, the real downloads, this checkout's API and a
stand-in for the language model. Needs the CLI installed, Node for the Studio, and
ports 7474, 7687 and 8000 free.

    python scripts/check_native.py [command that runs spaider]
    python scripts/check_native.py --package backend/dist/*.whl    # not from this checkout, but as in a release
"""
from __future__ import annotations

import functools
import http.server
import json
import os
import re
import subprocess
import sys
import tempfile
import threading
import time
import tomllib
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parents[1]
# With --package FILE, the server comes from that package, as it does for everyone who has no checkout.
PACKAGE = Path(sys.argv[2]).resolve() if sys.argv[1:2] == ["--package"] else None
COMMAND = [] if PACKAGE else sys.argv[1:] or ["spaider"]
FROM_PACKAGE = """
import os, sys
from spaider_cli.lib import native
native._SERVER_PACKAGE = sys.argv.pop(1)
os.chdir(os.environ["HOME"])
from spaider_cli.main import app
app()
"""
STUB = """
import uvicorn
from tests.stubs.openai_stub import OpenAIStub
app = OpenAIStub().app
app.get("/api/tags")(lambda: {"models": []})
uvicorn.run(app, host="127.0.0.1", port=9912, log_level="warning")
"""
MODEL = "http://127.0.0.1:9912"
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


def studio_opens_signed_in() -> None:
    """What a browser does with the address from `spaider studio`."""
    link = re.search(r"http://localhost:8000/login#code=\S+", spaider("studio", "--print"))
    check(link is not None, "the Studio is served without Docker")
    browser = httpx.Client(base_url="http://localhost:8000", headers={"X-Spaider-Studio": "1"}, follow_redirects=True)
    page = browser.get(link[0])
    check(page.status_code == 200 and "/_next/static/" in page.text, "the sign-in page loads")
    code = {"code": link[0].partition("#code=")[2]}
    check(browser.post("/api/v1/auth/session", json=code).status_code == 201, "the code signs in")
    check(browser.get("/api/v1/agents").status_code == 200, "the browser is signed in")
    check(browser.post("/api/v1/auth/session", json=code).status_code == 401, "the code works once")


def serve_package() -> None:
    handler = functools.partial(http.server.SimpleHTTPRequestHandler, directory=str(PACKAGE.parent))
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    address = f"http://127.0.0.1:{server.server_port}/spaider_backend-{{version}}-py3-none-any.whl"
    COMMAND[:] = [sys.executable, "-c", FROM_PACKAGE, address]


def versions_are_those_of_the_lock(python: Path) -> None:
    lock = tomllib.loads((ROOT / "backend" / "uv.lock").read_text())["package"]
    locked = {(package["name"], package.get("version")) for package in lock}
    names = "import importlib.metadata as m, json; print(json.dumps([[d.name, d.version] for d in m.distributions()]))"
    installed = json.loads(subprocess.run([python, "-c", names], capture_output=True, text=True, check=True).stdout)
    # pip is in the environment before anything is installed, and uv only reads the lock.
    other = [
        f"{name} {version}" for name, version in installed
        if name.lower().replace("_", "-").replace(".", "-") not in ("pip", "setuptools", "uv", "spaider-backend")
        and (name.lower().replace("_", "-").replace(".", "-"), version) not in locked
    ]
    check(len(installed) > 80 and not other, f"every library has the version it was tested with {other or ''}")


def main() -> None:
    os.environ["HOME"] = tempfile.mkdtemp(prefix="spaider-native-")
    if PACKAGE:
        serve_package()
    os.environ["COLUMNS"] = "200"
    for name in ("SPAIDER_CONFIG", "SPAIDER_API_KEY", "SPAIDER_API_BASE", "SPAIDER_AGENT_ID"):
        os.environ.pop(name, None)
    from spaider_cli.commands.mcp import DEFAULT_MCP_URL
    from spaider_cli.lib import client, config, llm, native

    stub = None
    try:
        spaider("up", "--native")
        versions_are_those_of_the_lock(native._python())
        stub = subprocess.Popen([str(native._python()), "-c", STUB], cwd=ROOT / "backend")
        for _ in range(50):
            if llm.validate_ollama_local(MODEL).ok:
                break
            time.sleep(0.2)
        # Most people who try this have a SpAIder in Docker, and its key.
        config.save(api_key="sk-from-docker", agent_id="kb-from-docker")
        setup = ("init", "--native", "--provider", "ollama", "--llm-base-url", MODEL, "--skip-mcp")
        check("The settings or the Studio changed" in spaider(*setup, "--review", "everyone"), "new settings restart the API")
        check(client.accepts(config.load()["api_key"]), "the new owner's key is in use")
        studio_opens_signed_in()
        asked = httpx.post(DEFAULT_MCP_URL, json={}, headers={"Accept": "application/json, text/event-stream"})
        check(asked.status_code == 401, "an editor reaches MCP at the address that it is given")
        kept = [json.loads(path.read_text())["api_key"] for path in config.config_path().parent.glob("*.backup-*")]
        check(kept == ["sk-from-docker"], "the earlier key is kept")
        spaider(*setup)
        check(len(list(config.config_path().parent.glob("*.backup-*"))) == 1, "running it again changes nothing")

        # The stand-in answers like OpenAI, not like Ollama.
        native.write_settings({
            "LLM_PROVIDER": "openai", "LLM_MODEL": "gpt-4o", "LLM_API_KEY": "stub", "LLM_BASE_URL": f"{MODEL}/v1",
            "EMBEDDING_PROVIDER": "openai", "EMBEDDING_MODEL": "text-embedding-3-small", "EMBEDDING_API_KEY": "stub",
            "EMBEDDING_BASE_URL": f"{MODEL}/v1", "EMBEDDING_DIMENSIONS": "1536",
        })
        spaider("up", "--native")
        spaider("ingest", STATEMENT)
        check(STATEMENT not in spaider("recall", "CEO of Zephyr"), "a statement waits for approval")
        [proposal] = json.loads(spaider("review", "list", "--json"))
        spaider("review", "accept", proposal["id"])
        check(STATEMENT in spaider("recall", "CEO of Zephyr"), "an approved statement is recalled")

        spaider("down")
        check(not native.running(), "everything has stopped")
        check("Already stopped" in spaider("down"), "stopping it again does not reach for Docker")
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
