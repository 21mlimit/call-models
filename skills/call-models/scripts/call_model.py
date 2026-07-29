#!/usr/bin/env python3
"""CLI for deterministic cross-model routing."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import shlex
import sys
from typing import List, Optional

from router_core import (
    RouterError,
    VALID_MODES,
    build_delegated_prompt,
    list_models,
    load_registry,
    model_index,
    registry_path,
    render_invocation,
    resolve_model,
    routing_policy,
    run_doctor,
    run_model,
)

VERSION = "3.0.4"


def read_prompt(args: argparse.Namespace) -> str:
    if args.prompt is not None:
        return args.prompt
    if args.prompt_file is not None:
        try:
            return args.prompt_file.read_text(encoding="utf-8")
        except OSError as exc:
            raise RouterError(
                f"Could not read prompt file {args.prompt_file}: {exc}"
            ) from exc
    if sys.stdin.isatty():
        raise RouterError("Provide --prompt, --prompt-file, or pipe a prompt on stdin")
    return sys.stdin.read()


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Resolve or call a registered model with explicit effort."
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {VERSION}")
    parser.add_argument("--registry", type=Path)
    parser.add_argument("--model", help="Registered model alias")
    parser.add_argument("--effort", help="Model-specific reasoning effort")
    parser.add_argument("--mode", choices=VALID_MODES, default=None)
    parser.add_argument("--cwd", type=Path, default=Path.cwd())
    parser.add_argument(
        "--caller-runtime",
        choices=("codex", "claude"),
        help="Current runtime for native-dispatch eligibility",
    )
    prompt_group = parser.add_mutually_exclusive_group()
    prompt_group.add_argument("--prompt")
    prompt_group.add_argument("--prompt-file", type=Path)
    parser.add_argument("--timeout", type=float, help="Child timeout in seconds")
    parser.add_argument(
        "--allow-nested-ultra",
        action="store_true",
        help="Allow nested Ultra fan-out after explicit user authorization",
    )
    parser.add_argument(
        "--allow-write",
        action="store_true",
        help="Authorize a live implementation-mode child to modify files",
    )
    parser.add_argument(
        "--output-format",
        choices=("text", "json", "raw"),
        default="text",
    )
    parser.add_argument("--no-log", action="store_true")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--list", action="store_true", help="List registered models")
    parser.add_argument(
        "--policy",
        action="store_true",
        help="Show task-routing tags and money-path safety policy",
    )
    parser.add_argument(
        "--resolve",
        action="store_true",
        help="Return the minimal resolved route without loading registry text into a model",
    )
    parser.add_argument("--doctor", action="store_true")
    parser.add_argument(
        "--skip-auth",
        "--no-auth-check",
        dest="skip_auth",
        action="store_true",
        help="Skip auth commands during --doctor (alias: --no-auth-check)",
    )
    parser.add_argument("--validate", action="store_true")
    return parser


def _require_model(args: argparse.Namespace) -> str:
    if not args.model:
        raise RouterError("--model is required for this operation")
    return args.model


def _dry_run(
    registry: dict,
    args: argparse.Namespace,
    mode: str,
) -> dict:
    model_id = _require_model(args)
    prompt = read_prompt(args)
    resolved = resolve_model(
        registry,
        model_id,
        args.effort,
        mode,
        args.caller_runtime,
    )
    model = model_index(registry)[model_id]
    cwd = args.cwd.expanduser().resolve()
    if not cwd.is_dir():
        raise RouterError(f"Working directory does not exist: {cwd}")
    delegated_prompt = build_delegated_prompt(prompt, mode)
    command, _stdin_prompt, effective_prompt = render_invocation(
        model,
        resolved["effort"],
        mode,
        delegated_prompt,
        cwd,
    )
    display = []
    templates = model["launcher"]["commands"][mode]
    for template, token in zip(templates, command):
        if "{PROMPT}" in template:
            display.append(
                token.replace(
                    effective_prompt,
                    f"<PROMPT:{len(effective_prompt)} chars>",
                )
            )
        else:
            display.append(token)
    return {
        "model": model_id,
        "effort": resolved["effort"],
        "effort_control": resolved["effort_control"],
        "mode": mode,
        "cwd": str(cwd),
        "prompt_chars": len(prompt),
        "argv": display,
        "shell_preview": shlex.join(display),
        "warnings": resolved["warnings"],
        "requires_allow_write": mode == "implementation",
    }


def main(argv: Optional[List[str]] = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        selected_registry_path = registry_path(args.registry)
        registry = load_registry(selected_registry_path)
        mode = args.mode or registry.get("defaults", {}).get("mode", "read-only")

        if args.validate:
            print(
                json.dumps(
                    {
                        "status": "ok",
                        "registry": str(selected_registry_path),
                        "models": len(registry["models"]),
                    },
                    indent=2,
                )
            )
            return 0
        if args.list:
            print(json.dumps({"models": list_models(registry)}, indent=2))
            return 0
        if args.policy:
            print(json.dumps(routing_policy(registry), indent=2))
            return 0
        if args.doctor:
            report = run_doctor(
                registry,
                model_id=args.model,
                check_auth=not args.skip_auth,
            )
            print(json.dumps(report, indent=2))
            return 2 if report["status"] == "error" else 0
        if args.resolve:
            model_id = _require_model(args)
            print(
                json.dumps(
                    resolve_model(
                        registry,
                        model_id,
                        args.effort,
                        mode,
                        args.caller_runtime,
                    ),
                    indent=2,
                )
            )
            return 0
        if args.dry_run:
            print(json.dumps(_dry_run(registry, args, mode), indent=2))
            return 0

        model_id = _require_model(args)
        if mode == "implementation" and not args.allow_write:
            raise RouterError(
                "implementation mode requires --allow-write after explicit "
                "user authorization"
            )
        prompt = read_prompt(args)
        artifacts = run_model(
            registry=registry,
            model_id=model_id,
            effort=args.effort,
            mode=mode,
            prompt=prompt,
            cwd=args.cwd,
            timeout_seconds=args.timeout,
            allow_nested_ultra=args.allow_nested_ultra,
            write_authorized=args.allow_write,
            write_log=not args.no_log,
        )
        envelope = artifacts.envelope
        if args.output_format == "json":
            print(json.dumps(envelope, indent=2))
        elif args.output_format == "raw":
            if artifacts.stderr:
                print(artifacts.stderr, file=sys.stderr, end="")
            if artifacts.stdout:
                print(artifacts.stdout, end="")
        else:
            if envelope["output"]:
                print(envelope["output"])
            if envelope["exit_code"] != 0:
                diagnostic = envelope["diagnostics"]["stderr_tail"]
                if diagnostic:
                    print(diagnostic, file=sys.stderr)
        return int(envelope["exit_code"])
    except RouterError as exc:
        print(f"call-models: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
