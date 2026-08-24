from __future__ import annotations

import re
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
WORKFLOW_DIR = ROOT / ".github" / "workflows"
PR_WORKFLOWS = (
    "docs-patch-candidate.yml",
    "eval-from-issue.yml",
    "self-improve-docs.yml",
    "status-dashboard.yml",
)
TRUSTED_ASSOCIATIONS = frozenset({"OWNER", "MEMBER", "COLLABORATOR"})
STEP_START = re.compile(r"^      - (?:name|uses):")
STEP_NAME = re.compile(r"^      - name: (.+)$")


def eval_issue_is_trusted(labels: list[str], author_association: str) -> bool:
    return "eval" in labels and author_association in TRUSTED_ASSOCIATIONS


def workflow_text(name: str) -> str:
    return (WORKFLOW_DIR / name).read_text(encoding="utf-8")


def top_level_permissions(text: str) -> list[str]:
    lines = text.splitlines()
    start = lines.index("permissions:") + 1
    result: list[str] = []
    for line in lines[start:]:
        if line and not line.startswith(" "):
            break
        if line.strip():
            result.append(line.strip())
    return result


def secret_step_names(text: str) -> list[str]:
    lines = text.splitlines()
    names: list[str] = []
    for index, line in enumerate(lines):
        if "secrets.BOT_GITHUB_TOKEN" not in line:
            continue
        for candidate in range(index, -1, -1):
            if not STEP_START.match(lines[candidate]):
                continue
            match = STEP_NAME.match(lines[candidate])
            names.append(match.group(1) if match else lines[candidate].strip())
            break
        else:
            names.append("<job-or-workflow-scope>")
    return names


class EvalIssueTrustTests(unittest.TestCase):
    def test_trusted_associations_with_eval_label_are_allowed(self) -> None:
        for association in TRUSTED_ASSOCIATIONS:
            with self.subTest(association=association):
                self.assertTrue(eval_issue_is_trusted(["docs", "eval"], association))

    def test_public_and_unknown_associations_are_denied(self) -> None:
        for association in (
            "NONE",
            "CONTRIBUTOR",
            "FIRST_TIME_CONTRIBUTOR",
            "FIRST_TIMER",
            "MANNEQUIN",
            "",
        ):
            with self.subTest(association=association):
                self.assertFalse(eval_issue_is_trusted(["eval"], association))

    def test_eval_label_is_also_required(self) -> None:
        self.assertFalse(eval_issue_is_trusted(["docs"], "OWNER"))

    def test_workflow_has_matching_fail_closed_guard(self) -> None:
        text = workflow_text("eval-from-issue.yml")
        self.assertIn("contains(github.event.issue.labels.*.name, 'eval')", text)
        self.assertIn(
            "contains(fromJSON('[\"OWNER\",\"MEMBER\",\"COLLABORATOR\"]'), "
            "github.event.issue.author_association)",
            text,
        )


class TokenBoundaryTests(unittest.TestCase):
    def test_pr_workflows_give_default_token_read_only_contents(self) -> None:
        for name in PR_WORKFLOWS:
            with self.subTest(workflow=name):
                self.assertEqual(top_level_permissions(workflow_text(name)), ["contents: read"])

    def test_bot_token_is_only_available_to_check_and_create_steps(self) -> None:
        expected_steps = ["Check bot token availability", "Create pull request"]
        for name in PR_WORKFLOWS:
            with self.subTest(workflow=name):
                self.assertCountEqual(secret_step_names(workflow_text(name)), expected_steps)

    def test_missing_token_keeps_no_write_skip_path(self) -> None:
        for name in PR_WORKFLOWS:
            text = workflow_text(name)
            with self.subTest(workflow=name):
                self.assertIn('echo "available=false" >> "$GITHUB_OUTPUT"', text)
                self.assertIn("if: steps.bot-token.outputs.available == 'true'", text)
                self.assertIn("if: steps.bot-token.outputs.available != 'true'", text)
                self.assertNotIn("if: env.BOT_GITHUB_TOKEN", text)

    def test_no_other_workflow_references_bot_token(self) -> None:
        actual = {
            path.name
            for path in WORKFLOW_DIR.glob("*.yml")
            if "secrets.BOT_GITHUB_TOKEN" in path.read_text(encoding="utf-8")
        }
        self.assertEqual(actual, set(PR_WORKFLOWS))

    def test_pat_docs_do_not_claim_issues_write(self) -> None:
        for relative_path in ("docs/GITHUB_SETUP.md", "docs/LOCAL_CODEX_ONLY_SETUP.md"):
            text = (ROOT / relative_path).read_text(encoding="utf-8")
            with self.subTest(document=relative_path):
                self.assertNotIn("- Issues: Read and write", text)
                self.assertIn("- Contents: Read and write", text)
                self.assertIn("- Pull requests: Read and write", text)


if __name__ == "__main__":
    unittest.main()
