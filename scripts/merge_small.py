#!/usr/bin/env python3
"""Merges the open pull requests that nobody has to decide on, once CI has passed.

    python scripts/merge_small.py            # says what it would do, and why
    python scripts/merge_small.py --merge    # does it

That is an update by Dependabot without a major version, or a pull request by a maintainer that touches only
documentation or only tests. Everything else waits for a person: what is not on a list here is not small.
Runs from main in .github/workflows/merge-small.yml, so a pull request cannot change the rules it is measured by.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import tomllib

MAINTAINERS = {"MYCL94"}
DEPENDABOT = "dependabot[bot]"
CHECK, ACTIONS_APP = "ci-ok", 15368

NEVER = re.compile(r"(^|/)\.")  # .github, and whatever else is hidden
VERSIONS = re.compile(r"(^|/)(pyproject\.toml|uv\.lock|package\.json|package-lock\.json)$")
DOCS = re.compile(r"^docs/[^.].*\.(md|png|jpg|svg)$|(^|/)(README|CHANGELOG)\.md$|^CONTRIBUTING\.md$")
TESTS = re.compile(
    r"^((backend|cli|benchmarks|sdk/\w+)/tests/(.+/)?test_\w+\.py"
    r"|sdk/typescript/tests/.+\.test\.ts"
    r"|frontend/e2e/[\w-]+\.spec\.ts"
    r"|frontend/src/.+\.test\.tsx?)$"
)


def majors(path: str, text: str) -> dict[str, set[str]]:
    """The major versions of every package in a lock file."""
    if path.endswith("uv.lock"):
        found = [(package["name"], package.get("version")) for package in tomllib.loads(text)["package"]]
    else:
        packages = json.loads(text)["packages"].items()
        found = [(place.split("node_modules/")[-1], package.get("version")) for place, package in packages if place]
    seen: dict[str, set[str]] = {}
    for name, version in found:
        seen.setdefault(name, set()).add(str(version).split(".")[0])
    return seen


def jumps(path: str, before: str, after: str) -> list[str]:
    """Packages that a lock file takes to a major version it did not have. Dependabot does not name all of them."""
    old = majors(path, before)
    return sorted(name for name, versions in majors(path, after).items() if name in old and not versions <= old[name])


def why_not(pull: dict, files: list[dict], commits: list[dict], checks: list[dict], read) -> str | None:
    """What stands in the way of merging this without a person, or None. `read(path, ref)` gets a file."""
    author, home = pull["user"]["login"], pull["base"]["repo"]["full_name"]
    if pull["draft"]:
        return "is a draft"
    if pull["base"]["ref"] != "main" or (pull["head"]["repo"] or {}).get("full_name") != home:
        return "does not come from this repository, or does not go to main"
    if author not in MAINTAINERS | {DEPENDABOT}:
        return f"is by {author}"
    if not files or len(files) >= 100 or not commits or len(commits) >= 100:
        return "is too large to look at, or empty"

    # Of a file that was renamed, both names count.
    paths = [path for file in files for path in (file["filename"], file.get("previous_filename")) if path]
    if any(NEVER.search(path) for path in paths):
        return "touches a hidden file or folder, such as .github"
    if author == DEPENDABOT:
        signed = [commit["commit"]["verification"]["verified"] for commit in commits]
        if {(commit["author"] or {}).get("login") for commit in commits} != {DEPENDABOT} or not all(signed):
            return "has a commit that is not by Dependabot"
        if not all(VERSIONS.search(path) for path in paths):
            return "touches more than versions"
        said = "\n".join(commit["commit"]["message"] for commit in commits)
        updates = re.findall(r"^  update-type: version-update:semver-(\w+)$", said, re.M)
        if not updates or len(updates) != len(re.findall(r"^- dependency-name:", said, re.M)):
            return "does not say how large each update is"
        if not set(updates) <= {"minor", "patch"}:
            return "contains a major version"
        for path in paths:
            if path.endswith(("uv.lock", "package-lock.json")):
                if jumped := jumps(path, read(path, "main"), read(path, pull["head"]["sha"])):
                    return f"contains a major version: {', '.join(jumped)}"
    elif all(DOCS.search(path) for path in paths):
        pass
    elif all(TESTS.search(path) for path in paths):
        if any(file["status"] in ("removed", "renamed") for file in files):
            return "takes a test away"
    else:
        return "touches more than documentation, or more than tests"

    if {(commit["author"] or {}).get("login") for commit in commits} != {author}:
        return "has a commit by someone else"
    results = [check["conclusion"] for check in checks if check["name"] == CHECK and check["app"]["id"] == ACTIONS_APP]
    if not results or set(results) != {"success"}:
        return f"{CHECK} has not passed"
    return None


def gh(*args: str) -> str:
    return subprocess.run(["gh", *args], check=True, capture_output=True, text=True).stdout


def get(path: str):
    return json.loads(gh("api", path))


def main() -> int:
    if os.environ.get("CREW_STOPPED", "").lower() == "true":
        print("Stopped by CREW_STOPPED. Nothing is merged.")
        return 0
    repo = os.environ["GITHUB_REPOSITORY"]

    def read(path: str, ref: str) -> str:
        return gh("api", "-H", "Accept: application/vnd.github.raw", f"repos/{repo}/contents/{path}?ref={ref}")

    failed = False
    for pull in get(f"repos/{repo}/pulls?state=open&base=main&per_page=100"):
        number, head = pull["number"], pull["head"]["sha"]
        try:
            files = get(f"repos/{repo}/pulls/{number}/files?per_page=100")
            commits = get(f"repos/{repo}/pulls/{number}/commits?per_page=100")
            checks = get(f"repos/{repo}/commits/{head}/check-runs?check_name={CHECK}&filter=latest")["check_runs"]
            reason = why_not(pull, files, commits, checks, read)
        except (subprocess.CalledProcessError, KeyError, ValueError) as error:
            reason = f"it could not be looked at ({type(error).__name__})"
        if reason:
            print(f"#{number} waits for a person: {reason}.")
        elif "--merge" not in sys.argv:
            print(f"#{number} would be merged.")
        else:
            try:
                # Only what was looked at: if something was pushed in between, GitHub refuses.
                gh("pr", "merge", str(number), "--repo", repo, "--squash", "--match-head-commit", head)
                print(f"#{number} is merged.")
            except subprocess.CalledProcessError as error:
                failed = True
                print(f"#{number} could not be merged: {error.stderr.strip()}")
    return int(failed)


if __name__ == "__main__":
    sys.exit(main())
