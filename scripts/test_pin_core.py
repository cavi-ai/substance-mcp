"""Focused pin workflow tests. Run with uv run --no-project --with packaging."""

import json
import unittest
from unittest.mock import patch

from packaging.version import Version

from scripts import pin_core

REPO = "example/server"
BRANCH = "main"
HEAD = "ab" * 20


def pull(number, version, *, author=pin_core.BOT, repo=REPO, base=BRANCH):
    return {
        "number": number,
        "user": {"login": author},
        "head": {
            "ref": pin_core.BRANCH_PREFIX + version,
            "repo": {"full_name": repo},
            "sha": HEAD,
        },
        "base": {"ref": base},
        "title": pin_core.TITLE_PREFIX + version,
    }


class PinCoreTest(unittest.TestCase):
    def test_stale_release_does_not_resolve_or_change_the_lock(self):
        with patch.object(pin_core, "locked_version", return_value=Version("0.1.10")), (
            patch.object(pin_core, "run")
        ) as run:
            self.assertIsNone(pin_core.resolve("0.1.9", automatic=True))
        run.assert_not_called()

    def test_manual_request_can_select_an_older_version(self):
        versions = [Version("0.1.10"), Version("0.1.9")]
        with patch.object(pin_core, "locked_version", side_effect=versions), (
            patch.object(pin_core, "run")
        ) as run:
            self.assertEqual(pin_core.resolve("0.1.9", automatic=False), tuple(versions))
        run.assert_called_once_with("uv", "lock", "--upgrade-package", "cavi-mcp-core==0.1.9")

    def test_automatic_pin_cannot_supersede_a_newer_pending_pin(self):
        with patch.object(pin_core, "open_pulls", return_value=[pull(1, "0.1.10")]), (
            patch.object(pin_core, "ensure_branch")
        ) as ensure_branch:
            pin_core.publish(REPO, BRANCH, Version("0.1.8"), Version("0.1.9"), automatic=True)
        ensure_branch.assert_not_called()

    def test_orphan_branch_gets_a_pr_and_dispatch_before_cleanup(self):
        older = pull(1, "0.1.8")
        other_base = pull(2, "0.1.8", base="other")
        human = pull(3, "0.1.7", author="contributor")
        fork = pull(4, "0.1.6", repo="contributor/server")
        newer = pull(5, "0.1.10")
        pulls = [older, other_base, human, fork, newer]
        events = []
        with (
            patch.object(pin_core, "open_pulls", return_value=pulls),
            patch.object(pin_core, "ensure_branch", return_value=HEAD) as ensure_branch,
            patch.object(pin_core, "output", side_effect=lambda *args: events.append(args) or (
                "6" if "POST" in args else "[]"
            )),
            patch.object(pin_core, "run", side_effect=lambda *args: events.append(args)),
        ):
            pin_core.publish(REPO, BRANCH, Version("0.1.8"), Version("0.1.9"), automatic=False)
        ensure_branch.assert_called_once_with(
            "bot/pin-core-0.1.9", "chore: pin cavi-mcp-core 0.1.9", None, False,
        )
        create, list_runs, dispatch, close = events
        self.assertIn("POST", create)
        self.assertIn("base=main", create)
        self.assertIn(HEAD, list_runs)
        self.assertIn("pin_pr=6", dispatch)
        self.assertEqual(close[:4], ("gh", "pr", "close", "1"))
        self.assertNotIn("--delete-branch", close)

    def test_retry_reuses_existing_pr_and_queued_ci(self):
        queued = json.dumps([{"status": "queued", "conclusion": ""}])
        with (
            patch.object(pin_core, "open_pulls", return_value=[pull(1, "0.1.9")]),
            patch.object(pin_core, "ensure_branch", return_value=HEAD),
            patch.object(pin_core, "output", return_value=queued) as output,
            patch.object(pin_core, "run") as run,
        ):
            pin_core.publish(REPO, BRANCH, Version("0.1.8"), Version("0.1.9"), automatic=True)
        output.assert_called_once()
        self.assertIn(HEAD, output.call_args.args)
        run.assert_not_called()
