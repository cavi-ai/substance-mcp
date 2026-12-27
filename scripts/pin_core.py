"""Propose cavi-mcp-core lock updates from the pin-core GitHub workflow."""

import json
import os
import subprocess
import sys
import tomllib
from pathlib import Path

from packaging.version import InvalidVersion, Version

BOT = "github-actions[bot]"
BOT_EMAIL = "41898282+github-actions[bot]@users.noreply.github.com"
BRANCH_PREFIX = "bot/pin-core-"
TITLE_PREFIX = "chore: pin cavi-mcp-core "
LOCK = "uv.lock"
CI = ".github/workflows/ci.yml"
REMOTE_GIT = ("git", "-c", "credential.helper=", "-c", "credential.helper=!gh auth git-credential")


def output(*command):
    return subprocess.check_output(command, text=True).strip()


def run(*command):
    subprocess.run(command, check=True)


def locked_version():
    with Path(LOCK).open("rb") as stream:
        packages = tomllib.load(stream)["package"]
    return Version(next(item["version"] for item in packages if item["name"] == "cavi-mcp-core"))


def pin_version(pr, repo, base):
    head = pr["head"]
    if (
        pr["user"]["login"] != BOT
        or (head["repo"] or {}).get("full_name") != repo
        or pr["base"]["ref"] != base
        or not head["ref"].startswith(BRANCH_PREFIX)
    ):
        return None
    version = head["ref"].removeprefix(BRANCH_PREFIX)
    if pr["title"] != TITLE_PREFIX + version:
        return None
    try:
        return Version(version)
    except InvalidVersion:
        return None


def open_pulls(repo):
    pages = json.loads(output(
        "gh", "api", "--method", "GET", f"repos/{repo}/pulls", "--paginate", "--slurp",
        "-f", "state=open", "-f", "per_page=100",
    ))
    return [pr for page in pages for pr in page]


def shares_branch(pr, repo, branch):
    return pr["head"]["ref"] == branch and (pr["head"]["repo"] or {}).get("full_name") == repo


def ensure_branch(branch, title, existing_head, shared):
    ref = f"refs/heads/{branch}"
    old_head = ""
    if output(*REMOTE_GIT, "ls-remote", "origin", ref):
        run(*REMOTE_GIT, "fetch", "--no-tags", "origin", ref)
        head = output("git", "rev-parse", "FETCH_HEAD")
        parents = output("git", "show", "-s", "--format=%P", head).split()
        commit_identity = output("git", "show", "-s", "--format=%an%n%ae%n%s", head)
        common = output("git", "merge-base", "HEAD", head)
        if (
            (existing_head and head != existing_head)
            or len(parents) != 1
            or common not in (parents[0], head)
            or commit_identity != f"{BOT}\n{BOT_EMAIL}\n{title}"
            or output("git", "diff", "--name-only", parents[0], head) != LOCK
            or output("git", "rev-parse", f"{head}:{LOCK}") != output("git", "hash-object", LOCK)
        ):
            raise SystemExit(f"Existing branch {branch} does not match the generated pin")
        current_ci = output("git", "rev-parse", f"HEAD:{CI}")
        same_ci = output("git", "rev-parse", f"{head}:{CI}") == current_ci
        if common != head and same_ci:
            return head
        if shared:
            raise SystemExit(f"Cannot refresh {branch} because another PR uses it")
        old_head = head
    elif existing_head:
        raise SystemExit(f"The branch for the existing pin PR disappeared: {branch}")

    # Refresh a verified older pin when its branch cannot run the current CI.
    run("git", "config", "user.name", BOT)
    run("git", "config", "user.email", BOT_EMAIL)
    run("git", "add", "--", LOCK)
    run("git", "commit", "--quiet", "-m", title)
    run(
        *REMOTE_GIT, "push", "--quiet", f"--force-with-lease={ref}:{old_head}",
        "origin", f"HEAD:{ref}",
    )
    return output("git", "rev-parse", "HEAD")


def resolve(requested, automatic):
    current = locked_version()
    if requested and automatic and Version(requested) <= current:
        return None
    requirement = f"cavi-mcp-core=={Version(requested)}" if requested else "cavi-mcp-core"
    run("uv", "lock", "--upgrade-package", requirement)
    version = locked_version()
    if version == current or (automatic and version < current):
        return None
    return current, version


def publish(repo, base, current, version, automatic):
    branch = BRANCH_PREFIX + str(version)
    title = TITLE_PREFIX + str(version)
    pulls = open_pulls(repo)
    if automatic and any(
        pending is not None and pending > version
        for pending in (pin_version(pr, repo, base) for pr in pulls)
    ):
        return

    branch_pulls = [pr for pr in pulls if shares_branch(pr, repo, branch)]
    existing = next((pr for pr in branch_pulls if pr["base"]["ref"] == base), None)
    if existing and pin_version(existing, repo, base) != version:
        raise SystemExit(f"An unrelated pull request already uses {branch}")
    existing_head = existing["head"]["sha"] if existing else None
    shared = any(pr["base"]["ref"] != base for pr in branch_pulls)
    head = ensure_branch(branch, title, existing_head, shared)
    if existing:
        number = existing["number"]
    else:
        number = int(output(
            "gh", "api", "--method", "POST", f"repos/{repo}/pulls", "--jq", ".number",
            "-f", f"head={branch}", "-f", f"base={base}", "-f", f"title={title}",
            "-f", f"body=- cavi-mcp-core {current} -> {version}",
        ))

    # The PR event from GITHUB_TOKEN requires approval. Dispatch CI for this exact pin.
    runs = json.loads(output(
        "gh", "run", "list", "--repo", repo, "--workflow", "ci.yml", "--branch", branch,
        "--commit", head, "--event", "workflow_dispatch", "--json", "status,conclusion",
    ))
    ci_started = any(
        ci_run["status"] != "completed" or ci_run["conclusion"] == "success"
        for ci_run in runs
    )
    if not ci_started:
        run(
            "gh", "workflow", "run", "ci.yml", "--repo", repo, "--ref", branch,
            "-f", f"pin_pr={number}",
        )

    pulls = open_pulls(repo)
    for pr in pulls:
        obsolete = pin_version(pr, repo, base)
        if obsolete is None or obsolete >= version:
            continue
        shared = any(
            other["number"] != pr["number"] and shares_branch(other, repo, pr["head"]["ref"])
            for other in pulls
        )
        delete_branch = [] if shared else ["--delete-branch"]
        run(
            "gh", "pr", "close", str(pr["number"]), "--repo", repo, *delete_branch,
            "--comment", "Superseded by a newer cavi-mcp-core pin.",
        )


if __name__ == "__main__":
    automatic = os.environ["GITHUB_EVENT_NAME"] == "repository_dispatch"
    if sys.argv[1] == "resolve":
        resolved = resolve(os.environ["VERSION"], automatic)
        if resolved:
            current, version = resolved
            with Path(os.environ["GITHUB_OUTPUT"]).open("a") as stream:
                stream.write(f"current={current}\nversion={version}\n")
    elif sys.argv[1] == "publish":
        publish(
            os.environ["GITHUB_REPOSITORY"], os.environ["BASE_BRANCH"],
            Version(os.environ["CURRENT_VERSION"]), Version(os.environ["VERSION"]), automatic,
        )
    else:
        raise SystemExit("Expected resolve or publish")
