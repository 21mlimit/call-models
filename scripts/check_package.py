#!/usr/bin/env python3
"""Validate the repository and installed skill without third-party packages."""

from __future__ import annotations

import json
from pathlib import Path
import re
import subprocess
import sys


ROOT = Path(__file__).resolve().parent.parent
SKILL = ROOT / "skills" / "call-models"
SCRIPTS = SKILL / "scripts"


def fail(message: str, errors: list[str]) -> None:
    errors.append(message)


def frontmatter(path: Path, errors: list[str]) -> dict[str, str]:
    text = path.read_text(encoding="utf-8")
    match = re.match(r"\A---\n(.*?)\n---\n", text, re.DOTALL)
    if match is None:
        fail(f"{path}: missing YAML frontmatter", errors)
        return {}
    values: dict[str, str] = {}
    for line in match.group(1).splitlines():
        if ":" not in line:
            fail(f"{path}: malformed frontmatter line: {line}", errors)
            continue
        key, value = line.split(":", 1)
        values[key.strip()] = value.strip()
    return values


def main() -> int:
    errors: list[str] = []
    required = (
        ROOT / "README.md",
        ROOT / "LICENSE",
        ROOT / "SECURITY.md",
        ROOT / "skills.sh.json",
        SKILL / "SKILL.md",
        SKILL / "models.json",
        SKILL / "agents" / "openai.yaml",
    )
    for path in required:
        if not path.is_file():
            fail(f"missing required file: {path.relative_to(ROOT)}", errors)

    if errors:
        print(json.dumps({"status": "error", "errors": errors}, indent=2))
        return 1

    metadata = frontmatter(SKILL / "SKILL.md", errors)
    if set(metadata) != {"name", "description"}:
        fail("SKILL.md frontmatter must contain only name and description", errors)
    if metadata.get("name") != SKILL.name:
        fail("SKILL.md name must match its directory", errors)
    if not metadata.get("description"):
        fail("SKILL.md description must not be empty", errors)

    try:
        skills_page = json.loads(
            (ROOT / "skills.sh.json").read_text(encoding="utf-8")
        )
        configured = {
            name
            for group in skills_page.get("groupings", [])
            for name in group.get("skills", [])
        }
        if SKILL.name not in configured:
            fail("skills.sh.json does not list call-models", errors)
    except (OSError, json.JSONDecodeError, AttributeError) as exc:
        fail(f"invalid skills.sh.json: {exc}", errors)

    try:
        evals = json.loads(
            (ROOT / "evals" / "cases.json").read_text(encoding="utf-8")
        )
        cases = evals["cases"]
        positives = sum(case.get("should_trigger") is True for case in cases)
        negatives = sum(case.get("should_trigger") is False for case in cases)
        if positives < 5 or negatives < 3:
            fail("evals require at least 5 positive and 3 negative cases", errors)
    except (OSError, json.JSONDecodeError, KeyError, TypeError) as exc:
        fail(f"invalid eval cases: {exc}", errors)

    forbidden_names = {"__pycache__", ".pytest_cache", ".DS_Store"}
    if (ROOT / ".git").is_dir():
        tracked = subprocess.run(
            ["git", "ls-files"],
            cwd=ROOT,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            check=False,
        )
        if tracked.returncode != 0:
            fail(f"could not inspect tracked files: {tracked.stderr.strip()}", errors)
        else:
            for name in tracked.stdout.splitlines():
                if any(part in forbidden_names for part in Path(name).parts):
                    fail(f"generated artifact is tracked: {name}", errors)

    secret_pattern = re.compile(
        r"(?:gh[pousr]_[A-Za-z0-9]{20,}|sk-[A-Za-z0-9_-]{20,}|"
        r"AIza[0-9A-Za-z_-]{20,})"
    )
    for path in ROOT.rglob("*"):
        if any(part in forbidden_names for part in path.parts):
            continue
        if path.is_symlink():
            fail(f"repository must not contain symlinks: {path.relative_to(ROOT)}", errors)
        if not path.is_file():
            continue
        if path.stat().st_size > 1_000_000:
            fail(f"unexpected large file: {path.relative_to(ROOT)}", errors)
        try:
            text = path.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            continue
        if ("/" + "Users" + "/") in text:
            fail(f"machine-specific path in {path.relative_to(ROOT)}", errors)
        if secret_pattern.search(text):
            fail(f"possible credential in {path.relative_to(ROOT)}", errors)
        if path.suffix == ".py":
            try:
                compile(text, str(path), "exec")
            except SyntaxError as exc:
                fail(f"Python syntax error in {path.relative_to(ROOT)}: {exc}", errors)

    sys.path.insert(0, str(SCRIPTS))
    try:
        from router_core import load_registry

        registry = load_registry(SKILL / "models.json")
        if len(registry["models"]) < 1:
            fail("models.json contains no models", errors)
    except Exception as exc:
        fail(f"registry validation failed: {exc}", errors)

    result = {
        "status": "ok" if not errors else "error",
        "skill": metadata.get("name"),
        "models": len(registry["models"]) if "registry" in locals() else 0,
        "errors": errors,
    }
    print(json.dumps(result, indent=2))
    return 0 if not errors else 1


if __name__ == "__main__":
    raise SystemExit(main())
