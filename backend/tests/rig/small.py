"""The browser tests, without Docker around the stack: stub model, API and Studio as plain processes.

    docker compose -p spaider-test -f backend/tests/docker-compose.test.yml up -d --wait neo4j redis
    cd frontend && npm ci && npx playwright install chromium && cd ..
    backend/.venv/bin/python backend/tests/rig/small.py                      # the Studio in its own server
    backend/.venv/bin/python backend/tests/rig/small.py --static             # the Studio that the API serves
    backend/.venv/bin/python backend/tests/rig/small.py -- e2e/smoke.spec.ts # some of them

Uses the databases of the backend tests, which it empties, and the ports of the rig. ClickHouse and
Kafka are not part of it, as in the setup without Docker. ``rig.py`` runs the whole stack.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import secrets
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path

import httpx

HERE = Path(__file__).resolve().parent
BACKEND, ROOT = HERE.parents[1], HERE.parents[2]
FRONTEND = ROOT / "frontend"
sys.path.insert(0, str(BACKEND))

from tests import _safety  # noqa: E402

API, STUDIO, MODEL = 18000, 13000, 9999
LOGS = HERE / "logs"
# There while this runs. A test writes the name of a process into it to have that restarted, and finds it empty
# when the new one was started. In the whole rig, a test restarts a container instead.
CONTROL = HERE / ".rig-control"


async def _empty_databases() -> None:
    from neo4j import AsyncGraphDatabase
    from redis.asyncio import Redis

    _safety.assert_safe_url(_safety.neo4j_uri_for_tests())
    _safety.assert_safe_url(_safety.redis_url_for_tests())
    auth = ("neo4j", _safety.neo4j_password_for_tests())
    async with AsyncGraphDatabase.driver(_safety.neo4j_uri_for_tests(), auth=auth) as driver:
        await _safety.assert_test_database(driver)
        await _safety.wipe_test_database(driver)
        async with driver.session() as session:
            names = [row["name"] async for row in await session.run("SHOW VECTOR INDEXES YIELD name")]
            for name in names:  # The stub's vectors are shorter than a model's.
                await session.run(f"DROP INDEX `{name}` IF EXISTS")
    redis = Redis.from_url(_safety.redis_url_for_tests())
    await redis.flushdb()
    await redis.aclose()


class Processes:
    def __init__(self) -> None:
        self._running: dict[str, subprocess.Popen] = {}
        self._commands: dict[str, dict] = {}
        self._stopping = threading.Event()
        self._restarts = threading.Thread(target=self._restart_on_request, daemon=True)

    def start(self, name: str, command: list[str], cwd: Path, **environment: str) -> None:
        LOGS.mkdir(exist_ok=True)
        (LOGS / f"{name}.log").write_text("")
        self._commands[name] = {"args": command, "cwd": cwd, "env": {**os.environ, **environment}}
        self._launch(name)

    def _launch(self, name: str) -> None:
        with (LOGS / f"{name}.log").open("a") as log:
            self._running[name] = subprocess.Popen(
                **self._commands[name], stdout=log, stderr=subprocess.STDOUT, start_new_session=True,
            )

    def restart_on_request(self) -> None:
        CONTROL.write_text("")
        self._restarts.start()

    def _restart_on_request(self) -> None:
        while not self._stopping.wait(0.2):
            if name := CONTROL.read_text().strip():
                self._end(self._running[name], 10)  # as long as `docker restart` waits
                self._launch(name)
                CONTROL.write_text("")

    def wait_for(self, url: str, seconds: int = 90) -> None:
        for _ in range(seconds * 2):
            if any(process.poll() is not None for process in self._running.values()):
                break
            try:
                if httpx.get(url, timeout=2).status_code < 500:
                    return
            except httpx.HTTPError:
                pass
            time.sleep(0.5)
        for log in sorted(LOGS.glob("*.log")):
            print(f"--- {log.name}\n" + "\n".join(log.read_text(errors="replace").splitlines()[-25:]), file=sys.stderr)
        raise SystemExit(f"{url} did not answer")

    @staticmethod
    def _end(process: subprocess.Popen, seconds: int) -> None:
        if process.poll() is None:
            os.killpg(process.pid, signal.SIGTERM)
        try:
            process.wait(seconds)
        except subprocess.TimeoutExpired:
            os.killpg(process.pid, signal.SIGKILL)
            process.wait()

    def stop(self) -> None:
        self._stopping.set()
        if self._restarts.is_alive():
            self._restarts.join()
        CONTROL.unlink(missing_ok=True)
        for process in reversed(self._running.values()):
            self._end(process, 15)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--static", action="store_true", help="test the Studio that the API serves")
    parser.add_argument("--keep", action="store_true", help="start everything and wait, without running the tests")
    parser.add_argument("tests", nargs="*", help="what to pass to playwright, after --")
    args = parser.parse_args()

    api, studio = f"http://localhost:{API}", f"http://localhost:{API if args.static else STUDIO}"
    npm = {"cwd": FRONTEND, "check": True}
    if args.static:
        subprocess.run([sys.executable, str(ROOT / "scripts" / "build_studio.py")], check=True)
    else:
        built = {"BACKEND_API_URL": f"{api}/api", "NEXT_PUBLIC_BACKEND_URL": f"{api}/api/v1"}
        subprocess.run(["npm", "run", "build"], env={**os.environ, **built}, **npm)
    asyncio.run(_empty_databases())

    token, running = secrets.token_hex(24), Processes()
    model = f"http://localhost:{MODEL}/v1"
    try:
        running.start("model", [sys.executable, "-m", "tests.stubs.serve", "--port", str(MODEL)], BACKEND)
        running.start(
            "api", [sys.executable, "-m", "uvicorn", "app.main:app", "--port", str(API)], BACKEND,
            NEO4J_URI=_safety.neo4j_uri_for_tests(), NEO4J_PASSWORD=_safety.neo4j_password_for_tests(),
            REDIS_URL=_safety.redis_url_for_tests(), SPAIDER_BOOTSTRAP_TOKEN=token,
            LLM_PROVIDER="openai", LLM_MODEL="gpt-4o-mini", LLM_API_KEY="stub", LLM_BASE_URL=model,
            EMBEDDING_API_KEY="stub", EMBEDDING_BASE_URL=model, EMBEDDING_DIMENSIONS="256",
            CORS_ORIGINS=f"http://localhost:{STUDIO}", RATE_LIMIT_REQUESTS_PER_MINUTE="6000",
            KAFKA_BOOTSTRAP_SERVERS="", CLICKHOUSE_HOST="", POSTGRES_URL="",
        )
        if not args.static:
            running.start(
                "studio", ["npx", "next", "start", "-p", str(STUDIO)], FRONTEND, BACKEND_API_URL=f"{api}/api",
            )
        running.wait_for(f"{api}/health")
        running.wait_for(f"{studio}/login")
        (HERE / ".rig-keys.json").unlink(missing_ok=True)
        state = HERE / ".rig-state.json"
        state.touch(mode=0o600)
        state.write_text(json.dumps({"api": api, "bootstrap_token": token}))
        subprocess.run([sys.executable, str(HERE / "seed.py")], check=True)
        running.restart_on_request()
        if args.keep:
            print(f"Studio: {studio}   API: {api}   Ctrl+C stops both")
            signal.pause()
        return subprocess.run(
            ["npx", "playwright", "test", *args.tests], cwd=FRONTEND, env={**os.environ, "RIG_STUDIO": studio},
        ).returncode
    except KeyboardInterrupt:
        return 0
    finally:
        running.stop()


if __name__ == "__main__":
    sys.exit(main())
