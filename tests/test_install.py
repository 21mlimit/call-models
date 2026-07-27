#!/usr/bin/env python3
"""Installer and symlink import tests."""

from __future__ import annotations

import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parent.parent
SOURCE = ROOT / "skills" / "call-models"
SCRIPT_DIR = SOURCE / "scripts"
sys.path.insert(0, str(SCRIPT_DIR))

from install import _configure_kimi_mcp, build_parser, install_skill


class InstallerTests(unittest.TestCase):
    def test_skills_sh_mcp_only_mode_is_available(self) -> None:
        args = build_parser().parse_args(["--mcp-only", "--configure-mcp"])
        self.assertTrue(args.mcp_only)
        self.assertTrue(args.configure_mcp)

    def test_install_backs_up_both_copies_and_is_idempotent(self) -> None:
        with tempfile.TemporaryDirectory(prefix="call-models-install-") as raw:
            root = Path(raw)
            codex_home = root / "codex"
            claude_home = root / "claude"
            old_codex = codex_home / "skills" / "call-models"
            old_claude = claude_home / "skills" / "call-models"
            old_codex.mkdir(parents=True)
            old_claude.mkdir(parents=True)
            (old_codex / "OLD").write_text("codex", encoding="utf-8")
            (old_claude / "OLD").write_text("claude", encoding="utf-8")
            backup = root / "backups"
            backup.mkdir(mode=0o755)

            result = install_skill(
                SOURCE, codex_home, claude_home, backup
            )
            canonical = Path(result["canonical"])
            link = Path(result["claude_link"])
            self.assertEqual(2, len(result["backups"]))
            self.assertEqual(0o700, backup.stat().st_mode & 0o777)
            self.assertTrue(link.is_symlink())
            self.assertEqual(canonical.resolve(), link.resolve())
            self.assertTrue((canonical / "scripts" / "router_core.py").is_file())

            validated = subprocess.run(
                [
                    sys.executable,
                    str(link / "scripts" / "call_model.py"),
                    "--validate",
                ],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                check=False,
            )
            self.assertEqual(0, validated.returncode, validated.stderr)
            self.assertEqual("ok", json.loads(validated.stdout)["status"])

            second = install_skill(
                SOURCE, codex_home, claude_home, backup
            )
            self.assertEqual([], second["backups"])
            self.assertEqual(
                canonical.resolve(), Path(second["claude_link"]).resolve()
            )

    def test_kimi_mcp_merge_preserves_existing_servers_and_is_idempotent(self) -> None:
        with tempfile.TemporaryDirectory(prefix="call-models-kimi-mcp-") as raw:
            root = Path(raw)
            canonical = root / "skill"
            server = canonical / "scripts" / "mcp_server.py"
            server.parent.mkdir(parents=True)
            server.write_text("# server\n", encoding="utf-8")
            kimi_home = root / "kimi"
            kimi_home.mkdir()
            config = kimi_home / "mcp.json"
            config.write_text(
                json.dumps(
                    {
                        "mcpServers": {
                            "existing": {"url": "https://example.invalid/mcp"}
                        }
                    }
                ),
                encoding="utf-8",
            )

            first = _configure_kimi_mcp(
                canonical, Path("/usr/bin/python3"), kimi_home
            )
            payload = json.loads(config.read_text(encoding="utf-8"))
            self.assertEqual("configured", first["status"])
            self.assertIn("existing", payload["mcpServers"])
            self.assertEqual(
                {
                    "command": "/usr/bin/python3",
                    "args": [str(server)],
                },
                payload["mcpServers"]["call-models"],
            )
            self.assertEqual(0o600, config.stat().st_mode & 0o777)
            self.assertEqual(0o700, kimi_home.stat().st_mode & 0o777)
            self.assertEqual(
                0o600,
                (kimi_home / ".mcp.json.call-models.lock").stat().st_mode
                & 0o777,
            )

            second = _configure_kimi_mcp(
                canonical, Path("/usr/bin/python3"), kimi_home
            )
            self.assertEqual("unchanged", second["status"])

    def test_kimi_mcp_invalid_json_aborts_without_temp_file(self) -> None:
        with tempfile.TemporaryDirectory(prefix="call-models-kimi-invalid-") as raw:
            root = Path(raw)
            canonical = root / "skill"
            server = canonical / "scripts" / "mcp_server.py"
            server.parent.mkdir(parents=True)
            server.write_text("# server\n", encoding="utf-8")
            kimi_home = root / "kimi"
            kimi_home.mkdir()
            config = kimi_home / "mcp.json"
            config.write_text("{invalid", encoding="utf-8")

            with self.assertRaisesRegex(Exception, "Could not parse"):
                _configure_kimi_mcp(
                    canonical, Path("/usr/bin/python3"), kimi_home
                )
            self.assertEqual("{invalid", config.read_text(encoding="utf-8"))
            self.assertEqual(
                [],
                list(kimi_home.glob(".mcp.json.call-models-*")),
            )


if __name__ == "__main__":
    unittest.main(verbosity=2)
