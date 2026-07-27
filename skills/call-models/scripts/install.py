#!/usr/bin/env python3
"""Install one canonical call-models skill and optionally configure MCP."""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import fcntl
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from typing import List, Optional
import uuid


SOURCE_DIR = Path(__file__).resolve().parent.parent


class InstallError(RuntimeError):
    pass


def _exists(path: Path) -> bool:
    return path.exists() or path.is_symlink()


def _same_path(left: Path, right: Path) -> bool:
    try:
        return left.samefile(right)
    except (FileNotFoundError, OSError):
        return left.resolve() == right.resolve()


def _backup_name(label: str) -> str:
    return label.replace("/", "-")


def _tree_digest(path: Path) -> str:
    digest = hashlib.sha256()
    for item in sorted(path.rglob("*")):
        if (
            "__pycache__" in item.parts
            or ".pytest_cache" in item.parts
            or item.suffix == ".pyc"
        ):
            continue
        relative = item.relative_to(path)
        digest.update(str(relative).encode("utf-8"))
        if item.is_symlink():
            digest.update(os.readlink(item).encode("utf-8"))
        elif item.is_file():
            digest.update(item.read_bytes())
    return digest.hexdigest()


def _move_to_backup(path: Path, backup_dir: Path, label: str) -> Optional[Path]:
    if not _exists(path):
        return None
    backup_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    if backup_dir.stat().st_mode & 0o077:
        backup_dir.chmod(0o700)
    target = backup_dir / _backup_name(label)
    suffix = 1
    while _exists(target):
        target = backup_dir / f"{_backup_name(label)}-{suffix}"
        suffix += 1
    shutil.move(str(path), str(target))
    return target


def install_skill(
    source: Path,
    codex_home: Path,
    claude_home: Path,
    backup_root: Path,
) -> dict:
    source = source.expanduser().resolve()
    if not (source / "SKILL.md").is_file():
        raise InstallError(f"Skill source is missing SKILL.md: {source}")

    canonical = codex_home.expanduser() / "skills" / "call-models"
    claude_link = claude_home.expanduser() / "skills" / "call-models"
    canonical.parent.mkdir(parents=True, exist_ok=True)
    claude_link.parent.mkdir(parents=True, exist_ok=True)
    backup_root.mkdir(parents=True, exist_ok=True, mode=0o700)
    if backup_root.stat().st_mode & 0o077:
        backup_root.chmod(0o700)
    backups: List[str] = []

    same_content = (
        canonical.is_dir()
        and not canonical.is_symlink()
        and _tree_digest(source) == _tree_digest(canonical)
    )
    if not (
        _exists(canonical)
        and (_same_path(source, canonical) or same_content)
    ):
        temporary = canonical.parent / f".call-models.install-{uuid.uuid4().hex}"
        shutil.copytree(
            source,
            temporary,
            ignore=shutil.ignore_patterns(
                "__pycache__",
                "*.pyc",
                ".pytest_cache",
            ),
        )
        backup = _move_to_backup(canonical, backup_root, "codex-call-models")
        if backup is not None:
            backups.append(str(backup))
        os.replace(temporary, canonical)

    if not (
        claude_link.is_symlink()
        and claude_link.resolve() == canonical.resolve()
    ):
        backup = _move_to_backup(claude_link, backup_root, "claude-call-models")
        if backup is not None:
            backups.append(str(backup))
        claude_link.symlink_to(canonical, target_is_directory=True)

    return {
        "canonical": str(canonical),
        "claude_link": str(claude_link),
        "claude_link_target": str(claude_link.resolve()),
        "backups": backups,
    }


def _run(command: List[str]) -> subprocess.CompletedProcess:
    return subprocess.run(
        command,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )


def _configure_kimi_mcp(
    canonical: Path,
    python: Path,
    kimi_home: Optional[Path] = None,
) -> dict:
    configured_home = os.environ.get("KIMI_CODE_HOME")
    home = (
        kimi_home
        or (Path(configured_home) if configured_home else Path.home() / ".kimi-code")
    ).expanduser()
    home.mkdir(parents=True, exist_ok=True, mode=0o700)
    if home.stat().st_mode & 0o077:
        home.chmod(0o700)
    config_path = home / "mcp.json"
    lock_path = home / ".mcp.json.call-models.lock"
    temporary: Optional[Path] = None
    with lock_path.open("a+", encoding="utf-8") as lock_handle:
        lock_path.chmod(0o600)
        fcntl.flock(lock_handle.fileno(), fcntl.LOCK_EX)
        if config_path.exists():
            try:
                payload = json.loads(config_path.read_text(encoding="utf-8"))
            except json.JSONDecodeError as exc:
                raise InstallError(
                    f"Could not parse Kimi MCP config {config_path}: {exc}"
                ) from exc
        else:
            payload = {}
        if not isinstance(payload, dict):
            raise InstallError(
                f"Kimi MCP config must be a JSON object: {config_path}"
            )
        servers = payload.setdefault("mcpServers", {})
        if not isinstance(servers, dict):
            raise InstallError(
                f"Kimi MCP config mcpServers must be an object: {config_path}"
            )

        entry = {
            "command": str(python),
            "args": [str(canonical / "scripts" / "mcp_server.py")],
        }
        changed = servers.get("call-models") != entry
        try:
            if changed:
                servers["call-models"] = entry
                temporary = home / f".mcp.json.call-models-{uuid.uuid4().hex}"
                temporary.write_text(
                    json.dumps(payload, indent=2) + "\n",
                    encoding="utf-8",
                )
                temporary.chmod(0o600)
                os.replace(temporary, config_path)
                temporary = None
            if config_path.exists() and config_path.stat().st_mode & 0o077:
                config_path.chmod(0o600)
        finally:
            if temporary is not None and temporary.exists():
                temporary.unlink()
    return {
        "status": "configured" if changed else "unchanged",
        "config": str(config_path),
    }


def configure_mcp(
    canonical: Path,
    python: Path,
    kimi_home: Optional[Path] = None,
) -> dict:
    server = canonical / "scripts" / "mcp_server.py"
    if not server.is_file():
        raise InstallError(f"MCP server is missing: {server}")

    results = {}
    clients = (
        (
            "codex",
            ["codex", "mcp", "get", "call-models", "--json"],
            ["codex", "mcp", "remove", "call-models"],
            [
                "codex",
                "mcp",
                "add",
                "call-models",
                "--",
                str(python),
                str(server),
            ],
        ),
        (
            "claude",
            ["claude", "mcp", "get", "call-models"],
            ["claude", "mcp", "remove", "--scope", "user", "call-models"],
            [
                "claude",
                "mcp",
                "add",
                "--scope",
                "user",
                "call-models",
                "--",
                str(python),
                str(server),
            ],
        ),
    )
    for name, get_command, remove_command, add_command in clients:
        if shutil.which(name) is None:
            results[name] = {"status": "skipped", "detail": "CLI not found"}
            continue
        existing = _run(get_command)
        if existing.returncode == 0:
            removed = _run(remove_command)
            if removed.returncode != 0:
                raise InstallError(
                    f"Could not replace {name} MCP config: "
                    f"{removed.stderr or removed.stdout}"
                )
        added = _run(add_command)
        if added.returncode != 0:
            raise InstallError(
                f"Could not configure {name} MCP: {added.stderr or added.stdout}"
            )
        results[name] = {"status": "configured"}
    if shutil.which("kimi") is None and kimi_home is None:
        results["kimi"] = {"status": "skipped", "detail": "CLI not found"}
    else:
        results["kimi"] = _configure_kimi_mcp(canonical, python, kimi_home)
    return results


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=(
            "Install call-models canonically under Codex and symlink Claude "
            "to that exact directory."
        )
    )
    parser.add_argument("--source", type=Path, default=SOURCE_DIR)
    parser.add_argument("--codex-home", type=Path, default=Path.home() / ".codex")
    parser.add_argument("--claude-home", type=Path, default=Path.home() / ".claude")
    parser.add_argument(
        "--backup-root",
        type=Path,
        help="Backup destination; defaults to a timestamped state directory",
    )
    parser.add_argument(
        "--configure-mcp",
        action="store_true",
        help="Replace the call-models MCP entry in Codex, Claude, and Kimi",
    )
    parser.add_argument(
        "--mcp-only",
        action="store_true",
        help=(
            "Configure MCP against --source in place without copying the skill; "
            "use this after installation with skills.sh"
        ),
    )
    parser.add_argument(
        "--python",
        type=Path,
        default=Path(sys.executable),
        help="Python interpreter stored in MCP configurations",
    )
    return parser


def main(argv: Optional[List[str]] = None) -> int:
    args = build_parser().parse_args(argv)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    backup_root = args.backup_root or (
        Path.home() / ".local" / "state" / "call-models" / "backups" / stamp
    )
    try:
        if args.mcp_only:
            canonical = args.source.expanduser().resolve()
            if not (canonical / "SKILL.md").is_file():
                raise InstallError(
                    f"Skill source is missing SKILL.md: {canonical}"
                )
            if not args.configure_mcp:
                raise InstallError("--mcp-only requires --configure-mcp")
            installed = {
                "canonical": str(canonical),
                "mode": "in-place",
                "backups": [],
            }
        else:
            installed = install_skill(
                args.source,
                args.codex_home,
                args.claude_home,
                backup_root,
            )
        result = {"status": "ok", "installed": installed}
        if args.configure_mcp:
            result["mcp"] = configure_mcp(
                Path(installed["canonical"]), args.python.expanduser().resolve()
            )
        print(json.dumps(result, indent=2))
        return 0
    except (InstallError, OSError) as exc:
        print(f"call-models install: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
