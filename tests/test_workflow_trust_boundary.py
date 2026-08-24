from __future__ import annotations

import json
import re
import tempfile
import unittest
from pathlib import Path
from typing import Any

import yaml


ROOT = Path(__file__).resolve().parents[1]
WORKFLOW_DIR = ROOT / ".github" / "workflows"
PR_WORKFLOW_TRIGGERS = {
    "docs-patch-candidate.yml": {"workflow_dispatch"},
    "eval-from-issue.yml": {"issues"},
    "self-improve-docs.yml": {"workflow_dispatch"},
    "status-dashboard.yml": {"schedule", "workflow_dispatch"},
}
TRUSTED_ASSOCIATIONS = frozenset({"OWNER", "MEMBER", "COLLABORATOR"})
UNTRUSTED_ASSOCIATIONS = (
    "NONE",
    "CONTRIBUTOR",
    "FIRST_TIME_CONTRIBUTOR",
    "FIRST_TIMER",
    "MANNEQUIN",
    "",
)
RAW_BOT_TOKEN = "${{ secrets.BOT_GITHUB_TOKEN }}"
BOT_TOKEN_BOOLEAN = "${{ secrets.BOT_GITHUB_TOKEN != '' }}"
TOKEN_RE = re.compile(
    r"""\s*(?:
        (?P<and>&&) |
        (?P<or>\|\|) |
        (?P<lparen>\() |
        (?P<rparen>\)) |
        (?P<comma>,) |
        (?P<string>'(?:[^']|'')*') |
        (?P<identifier>[A-Za-z_][A-Za-z0-9_.*-]*)
    )""",
    re.VERBOSE,
)


class GitHubActionsLoader(yaml.SafeLoader):
    """Safe YAML 1.2-like loader that preserves GitHub Actions' `on` key."""

    yaml_implicit_resolvers = {
        key: list(resolvers) for key, resolvers in yaml.SafeLoader.yaml_implicit_resolvers.items()
    }


for resolver_key, implicit_resolvers in GitHubActionsLoader.yaml_implicit_resolvers.items():
    GitHubActionsLoader.yaml_implicit_resolvers[resolver_key] = [
        resolver
        for resolver in implicit_resolvers
        if resolver[0] != "tag:yaml.org,2002:bool"
    ]
GitHubActionsLoader.add_implicit_resolver(
    "tag:yaml.org,2002:bool",
    re.compile(r"^(?:true|false)$", re.IGNORECASE),
    list("tTfF"),
)


def load_workflow(name: str) -> dict[str, Any]:
    path = WORKFLOW_DIR / name
    loaded = yaml.load(path.read_text(encoding="utf-8"), Loader=GitHubActionsLoader)
    if not isinstance(loaded, dict):
        raise TypeError(f"workflow must be a mapping: {path}")
    return loaded


def workflow_paths(directory: Path = WORKFLOW_DIR) -> tuple[Path, ...]:
    """Return every workflow extension accepted by GitHub Actions."""

    return tuple(sorted((*directory.glob("*.yml"), *directory.glob("*.yaml"))))


def event_names(workflow: dict[str, Any]) -> set[str]:
    events = workflow["on"]
    if isinstance(events, str):
        return {events}
    if isinstance(events, list):
        return set(events)
    if isinstance(events, dict):
        return set(events)
    raise TypeError(f"unsupported on value: {events!r}")


def only_job(workflow: dict[str, Any]) -> dict[str, Any]:
    jobs = workflow["jobs"]
    if len(jobs) != 1:
        raise AssertionError(f"expected one job, got {list(jobs)}")
    return next(iter(jobs.values()))


def find_step(job: dict[str, Any], name: str) -> dict[str, Any]:
    matches = [step for step in job["steps"] if step.get("name") == name]
    if len(matches) != 1:
        raise AssertionError(f"expected one {name!r} step, got {len(matches)}")
    return matches[0]


def scalar_references(value: Any, path: tuple[Any, ...] = ()) -> list[tuple[tuple[Any, ...], str]]:
    references: list[tuple[tuple[Any, ...], str]] = []
    if isinstance(value, dict):
        for key, child in value.items():
            references.extend(scalar_references(child, (*path, key)))
    elif isinstance(value, list):
        for index, child in enumerate(value):
            references.extend(scalar_references(child, (*path, index)))
    elif isinstance(value, str) and "secrets.BOT_GITHUB_TOKEN" in value:
        references.append((path, value))
    return references


class ExpressionParser:
    def __init__(self, expression: str):
        self.tokens = self._tokenize(expression)
        self.index = 0

    @staticmethod
    def _tokenize(expression: str) -> list[tuple[str, str]]:
        tokens: list[tuple[str, str]] = []
        position = 0
        while position < len(expression):
            match = TOKEN_RE.match(expression, position)
            if not match:
                if not expression[position:].strip():
                    break
                fragment = expression[position : position + 20]
                raise ValueError(f"unsupported expression near {fragment!r}")
            kind = match.lastgroup
            if kind is None:
                raise ValueError("token kind is missing")
            tokens.append((kind, match.group(kind)))
            position = match.end()
        return tokens

    def parse(self) -> tuple[Any, ...]:
        node = self._parse_or()
        if self.index != len(self.tokens):
            raise ValueError(f"unexpected token: {self.tokens[self.index]}")
        return node

    def _parse_or(self) -> tuple[Any, ...]:
        node = self._parse_and()
        while self._accept("or"):
            node = ("or", node, self._parse_and())
        return node

    def _parse_and(self) -> tuple[Any, ...]:
        node = self._parse_primary()
        while self._accept("and"):
            node = ("and", node, self._parse_primary())
        return node

    def _parse_primary(self) -> tuple[Any, ...]:
        if self._accept("lparen"):
            node = self._parse_or()
            self._expect("rparen")
            return node

        kind, value = self._expect("string", "identifier")
        if kind == "string":
            return ("literal", value[1:-1].replace("''", "'"))
        if value.casefold() == "true":
            return ("literal", True)
        if value.casefold() == "false":
            return ("literal", False)
        if not self._accept("lparen"):
            return ("identifier", value)

        arguments: list[tuple[Any, ...]] = []
        if not self._peek("rparen"):
            arguments.append(self._parse_or())
            while self._accept("comma"):
                arguments.append(self._parse_or())
        self._expect("rparen")
        return ("call", value, tuple(arguments))

    def _peek(self, kind: str) -> bool:
        return self.index < len(self.tokens) and self.tokens[self.index][0] == kind

    def _accept(self, kind: str) -> bool:
        if not self._peek(kind):
            return False
        self.index += 1
        return True

    def _expect(self, *kinds: str) -> tuple[str, str]:
        if self.index >= len(self.tokens) or self.tokens[self.index][0] not in kinds:
            actual = self.tokens[self.index] if self.index < len(self.tokens) else "<eof>"
            raise ValueError(f"expected {kinds}, got {actual}")
        token = self.tokens[self.index]
        self.index += 1
        return token


def evaluate_expression(node: tuple[Any, ...], context: dict[str, Any]) -> Any:
    kind = node[0]
    if kind == "literal":
        return node[1]
    if kind == "identifier":
        return context[node[1]]
    if kind == "and":
        return bool(evaluate_expression(node[1], context)) and bool(
            evaluate_expression(node[2], context)
        )
    if kind == "or":
        return bool(evaluate_expression(node[1], context)) or bool(
            evaluate_expression(node[2], context)
        )
    if kind != "call":
        raise ValueError(f"unsupported expression node: {kind}")

    function_name = node[1].casefold()
    arguments = [evaluate_expression(argument, context) for argument in node[2]]
    if function_name == "fromjson" and len(arguments) == 1:
        return json.loads(arguments[0])
    if function_name == "contains" and len(arguments) == 2:
        container, expected = arguments
        if isinstance(container, list):
            return any(str(item).casefold() == str(expected).casefold() for item in container)
        return str(expected).casefold() in str(container).casefold()
    raise ValueError(f"unsupported function call: {node[1]}/{len(arguments)}")


def expression_matches_trust_policy(expression: str) -> bool:
    try:
        node = ExpressionParser(expression).parse()
        for labels in ([], ["docs"], ["eval"], ["docs", "eval"]):
            for association in (*TRUSTED_ASSOCIATIONS, *UNTRUSTED_ASSOCIATIONS):
                context = {
                    "github.event.issue.labels.*.name": labels,
                    "github.event.issue.author_association": association,
                }
                actual = bool(evaluate_expression(node, context))
                expected = "eval" in labels and association in TRUSTED_ASSOCIATIONS
                if actual != expected:
                    return False
    except (KeyError, TypeError, ValueError):
        return False
    return True


def ast_operators(node: tuple[Any, ...]) -> list[str]:
    operators: list[str] = []
    if node[0] in {"and", "or"}:
        operators.append(node[0])
        operators.extend(ast_operators(node[1]))
        operators.extend(ast_operators(node[2]))
    elif node[0] == "call":
        for argument in node[2]:
            operators.extend(ast_operators(argument))
    return operators


class WorkflowStructureTests(unittest.TestCase):
    def test_github_loader_preserves_on_as_a_string_key(self) -> None:
        for path in workflow_paths():
            workflow = load_workflow(path.name)
            with self.subTest(workflow=path.name):
                self.assertIn("on", workflow)
                self.assertNotIn(True, workflow)

    def test_pr_workflow_triggers_exclude_fork_pull_request_events(self) -> None:
        for name, expected_events in PR_WORKFLOW_TRIGGERS.items():
            with self.subTest(workflow=name):
                self.assertEqual(event_names(load_workflow(name)), expected_events)

    def test_pull_request_target_is_forbidden_and_fork_workflows_have_no_pat(self) -> None:
        for path in workflow_paths():
            workflow = load_workflow(path.name)
            events = event_names(workflow)
            references = scalar_references(workflow)
            with self.subTest(workflow=path.name):
                self.assertNotIn("pull_request_target", events)
                if events & {"pull_request", "pull_request_target"}:
                    self.assertEqual(references, [])

    def test_workflow_discovery_includes_yml_and_yaml(self) -> None:
        with tempfile.TemporaryDirectory() as temporary_directory:
            directory = Path(temporary_directory)
            (directory / "first.yml").touch()
            (directory / "second.yaml").touch()
            (directory / "ignored.txt").touch()

            self.assertEqual(
                [path.name for path in workflow_paths(directory)],
                ["first.yml", "second.yaml"],
            )


class EvalIssueTrustTests(unittest.TestCase):
    def setUp(self) -> None:
        workflow = load_workflow("eval-from-issue.yml")
        self.guard = only_job(workflow)["if"]

    def test_job_guard_is_parsed_as_and_without_or(self) -> None:
        node = ExpressionParser(self.guard).parse()
        self.assertEqual(node[0], "and")
        self.assertEqual(ast_operators(node), ["and"])

    def test_actual_job_guard_matches_the_full_truth_table(self) -> None:
        self.assertTrue(expression_matches_trust_policy(self.guard))

    def test_unsafe_or_mutations_are_rejected(self) -> None:
        mutations = (
            self.guard.replace("&&", "||", 1),
            f"{self.guard} || true",
            self.guard.replace("'eval'", "'docs'"),
            self.guard.replace('"COLLABORATOR"]', '"COLLABORATOR","CONTRIBUTOR"]'),
        )
        for mutation in mutations:
            with self.subTest(mutation=mutation):
                self.assertFalse(expression_matches_trust_policy(mutation))

    def test_issue_trigger_shape_is_preserved(self) -> None:
        workflow = load_workflow("eval-from-issue.yml")
        self.assertEqual(workflow["on"], {"issues": {"types": ["opened", "edited", "labeled"]}})


class TokenBoundaryTests(unittest.TestCase):
    def test_pr_workflows_give_default_token_read_only_contents(self) -> None:
        for name in PR_WORKFLOW_TRIGGERS:
            workflow = load_workflow(name)
            job = only_job(workflow)
            with self.subTest(workflow=name):
                self.assertEqual(workflow["permissions"], {"contents": "read"})
                self.assertNotIn("permissions", job)

    def test_pat_value_is_only_consumed_by_create_pull_request(self) -> None:
        for name in PR_WORKFLOW_TRIGGERS:
            workflow = load_workflow(name)
            job = only_job(workflow)
            check_step = find_step(job, "Check bot token availability")
            create_step = find_step(job, "Create pull request")
            references = scalar_references(workflow)

            with self.subTest(workflow=name):
                self.assertEqual(
                    check_step["env"], {"BOT_TOKEN_AVAILABLE": BOT_TOKEN_BOOLEAN}
                )
                self.assertEqual(
                    check_step["run"].strip(),
                    'echo "available=$BOT_TOKEN_AVAILABLE" >> "$GITHUB_OUTPUT"',
                )
                self.assertNotIn("env", create_step)
                self.assertEqual(create_step["with"]["token"], RAW_BOT_TOKEN)
                self.assertEqual(
                    create_step["if"], "steps.bot-token.outputs.available == 'true'"
                )
                self.assertEqual(len(references), 2)
                self.assertCountEqual(
                    [value for _, value in references], [BOT_TOKEN_BOOLEAN, RAW_BOT_TOKEN]
                )
                raw_paths = [path for path, value in references if value == RAW_BOT_TOKEN]
                self.assertEqual(len(raw_paths), 1)
                self.assertEqual(raw_paths[0][-2:], ("with", "token"))

    def test_no_shell_step_or_env_receives_or_logs_pat_value(self) -> None:
        for name in PR_WORKFLOW_TRIGGERS:
            workflow = load_workflow(name)
            job = only_job(workflow)
            with self.subTest(workflow=name):
                self.assertNotIn("env", workflow)
                self.assertNotIn("env", job)
                for step in job["steps"]:
                    self.assertNotIn("BOT_GITHUB_TOKEN", step.get("env", {}))
                    self.assertNotIn("$BOT_GITHUB_TOKEN", step.get("run", ""))
                    self.assertNotIn("secrets.", step.get("run", ""))

    def test_missing_token_keeps_fail_closed_no_write_path(self) -> None:
        for name in PR_WORKFLOW_TRIGGERS:
            job = only_job(load_workflow(name))
            create_step = find_step(job, "Create pull request")
            skip_step = find_step(job, "Skip pull request without bot token")
            with self.subTest(workflow=name):
                self.assertEqual(
                    create_step["if"], "steps.bot-token.outputs.available == 'true'"
                )
                self.assertEqual(
                    skip_step["if"], "steps.bot-token.outputs.available != 'true'"
                )
                self.assertNotIn("uses", skip_step)
                self.assertNotIn("secrets.BOT_GITHUB_TOKEN", skip_step["run"])

    def test_no_other_workflow_references_bot_token(self) -> None:
        actual = {
            path.name
            for path in workflow_paths()
            if scalar_references(load_workflow(path.name))
        }
        self.assertEqual(actual, set(PR_WORKFLOW_TRIGGERS))

    def test_pat_docs_do_not_claim_issues_write(self) -> None:
        for relative_path in ("docs/GITHUB_SETUP.md", "docs/LOCAL_CODEX_ONLY_SETUP.md"):
            text = (ROOT / relative_path).read_text(encoding="utf-8")
            with self.subTest(document=relative_path):
                self.assertNotIn("- Issues: Read and write", text)
                self.assertIn("- Contents: Read and write", text)
                self.assertIn("- Pull requests: Read and write", text)


if __name__ == "__main__":
    unittest.main()
