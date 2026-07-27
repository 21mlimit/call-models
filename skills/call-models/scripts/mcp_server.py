#!/usr/bin/env python3
"""Dependency-free JSONL stdio MCP server for call-models."""

from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
import signal
import sys
import threading
from typing import Any, Dict, List, Optional

from router_core import (
    RouterError,
    list_models,
    load_registry,
    registry_path,
    resolve_model,
    routing_policy,
)


SERVER_NAME = "call-models"
SERVER_VERSION = "3.0.3"
SUPPORTED_PROTOCOLS = ("2025-11-25", "2025-06-18", "2024-11-05")
INSTRUCTIONS = (
    "Route model calls through call_model with an explicit model, effort, mode, "
    "and self-contained prompt. Default to read-only. Set allow_write=true only "
    "when the user explicitly authorized changes. Prefer resolve_model before "
    "native dispatch; native calls are valid only when native_eligible is true "
    "and the live tool schema accepts both model and effort. Nested Ultra is "
    "blocked by default. Routing depth, call-budget, fan-out, timeout, auth, and "
    "subscription safeguards apply across every call."
)


def _schemas(registry: Dict[str, Any]) -> List[Dict[str, Any]]:
    model_ids = [model["id"] for model in registry["models"]]
    effort_ids = sorted(
        {
            effort
            for model in registry["models"]
            for effort in model["supported_efforts"]
        }
    )
    timeout_max = registry["safeguards"]["max_timeout_seconds"]
    return [
        {
            "name": "call_model",
            "description": (
                "Call a registered AI model with validated effort, read/write "
                "mode, timeout, recursion guards, final-answer extraction, and "
                "structured run metadata."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "model": {"type": "string", "enum": model_ids},
                    "effort": {"type": "string", "enum": effort_ids},
                    "mode": {
                        "type": "string",
                        "enum": ["read-only", "implementation", "review"],
                        "default": "read-only",
                    },
                    "prompt": {"type": "string", "minLength": 1},
                    "cwd": {"type": "string"},
                    "timeout_seconds": {
                        "type": "number",
                        "exclusiveMinimum": 0,
                        "maximum": timeout_max,
                    },
                    "allow_write": {
                        "type": "boolean",
                        "default": False,
                        "description": (
                            "Set true only when the user explicitly authorized "
                            "implementation changes."
                        ),
                    },
                    "allow_nested_ultra": {
                        "type": "boolean",
                        "default": False,
                    },
                },
                "required": ["model", "prompt"],
                "additionalProperties": False,
            },
        },
        {
            "name": "resolve_model",
            "description": (
                "Resolve one model/effort/mode to a minimal route without "
                "loading the full registry into model context."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "model": {"type": "string", "enum": model_ids},
                    "effort": {"type": "string", "enum": effort_ids},
                    "mode": {
                        "type": "string",
                        "enum": ["read-only", "implementation", "review"],
                        "default": "read-only",
                    },
                    "caller_runtime": {
                        "type": "string",
                        "enum": ["codex", "claude"],
                    },
                },
                "required": ["model"],
                "additionalProperties": False,
            },
        },
        {
            "name": "list_models",
            "description": "List registered models and their effort capabilities.",
            "inputSchema": {
                "type": "object",
                "properties": {},
                "additionalProperties": False,
            },
        },
        {
            "name": "routing_policy",
            "description": (
                "Return task-routing tags, model tiers, and the mandatory "
                "money-path review overlay."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {},
                "additionalProperties": False,
            },
        },
        {
            "name": "doctor",
            "description": (
                "Check registry validity, binaries, subscription auth, model "
                "catalog effort drift, native-effort limits, and prompt privacy."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "model": {"type": "string", "enum": model_ids},
                    "check_auth": {"type": "boolean", "default": True},
                },
                "additionalProperties": False,
            },
        },
    ]


class McpServer:
    def __init__(self) -> None:
        self.registry_file = registry_path()
        self.registry = load_registry(self.registry_file)
        self.pending: Dict[str, asyncio.Task] = {}
        self.write_lock = asyncio.Lock()
        self.provider_slots = asyncio.Semaphore(
            int(self.registry["safeguards"]["max_parallel_per_chain"])
        )
        self.child_env = os.environ.copy()

    async def send(self, payload: Dict[str, Any]) -> None:
        encoded = json.dumps(payload, separators=(",", ":"))
        async with self.write_lock:
            sys.stdout.write(encoded + "\n")
            sys.stdout.flush()

    async def response(self, request_id: Any, result: Any) -> None:
        await self.send({"jsonrpc": "2.0", "id": request_id, "result": result})

    async def error(
        self,
        request_id: Any,
        code: int,
        message: str,
        data: Optional[Any] = None,
    ) -> None:
        error: Dict[str, Any] = {"code": code, "message": message}
        if data is not None:
            error["data"] = data
        await self.send({"jsonrpc": "2.0", "id": request_id, "error": error})

    async def handle_request(self, message: Dict[str, Any]) -> None:
        request_id = message.get("id")
        method = message.get("method")
        params = message.get("params") or {}
        try:
            if message.get("jsonrpc") != "2.0" or not isinstance(method, str):
                await self.error(request_id, -32600, "Invalid Request")
                return
            if not isinstance(params, dict):
                await self.error(request_id, -32602, "params must be an object")
                return
            if method == "initialize":
                requested = params.get("protocolVersion")
                protocol = (
                    requested if requested in SUPPORTED_PROTOCOLS else SUPPORTED_PROTOCOLS[0]
                )
                await self.response(
                    request_id,
                    {
                        "protocolVersion": protocol,
                        "capabilities": {"tools": {"listChanged": False}},
                        "serverInfo": {
                            "name": SERVER_NAME,
                            "version": SERVER_VERSION,
                        },
                        "instructions": INSTRUCTIONS,
                    },
                )
                return
            if method == "ping":
                await self.response(request_id, {})
                return
            if method == "tools/list":
                await self.response(request_id, {"tools": _schemas(self.registry)})
                return
            if method == "tools/call":
                result = await self.call_tool(params)
                await self.response(request_id, result)
                return
            await self.error(request_id, -32601, f"Method not found: {method}")
        except asyncio.CancelledError:
            raise
        except RouterError as exc:
            await self.error(request_id, -32602, str(exc))
        except Exception as exc:
            await self.error(
                request_id,
                -32603,
                "Internal call-models error",
                {"type": type(exc).__name__, "detail": str(exc)},
            )

    async def call_tool(self, params: Dict[str, Any]) -> Dict[str, Any]:
        name = params.get("name")
        arguments = params.get("arguments") or {}
        if not isinstance(arguments, dict):
            raise RouterError("Tool arguments must be an object")
        _validate_tool_arguments(name, arguments, self.registry)

        if name == "list_models":
            structured: Any = {"models": list_models(self.registry)}
        elif name == "routing_policy":
            structured = routing_policy(self.registry)
        elif name == "resolve_model":
            structured = resolve_model(
                self.registry,
                model_id=_required_string(arguments, "model"),
                effort=_optional_string(arguments, "effort"),
                mode=str(arguments.get("mode", "read-only")),
                caller_runtime=_optional_string(arguments, "caller_runtime"),
            )
        elif name == "doctor":
            command = self._base_cli_command()
            command.append("--doctor")
            model = _optional_string(arguments, "model")
            if model is not None:
                command.extend(["--model", model])
            if not arguments.get("check_auth", True):
                command.append("--skip-auth")
            structured = await self._run_router_cli(command)
        elif name == "call_model":
            structured = await self.call_model(arguments)
        else:
            raise RouterError(f"Unknown tool: {name}")

        is_error = bool(
            isinstance(structured, dict)
            and (
                structured.get("status") in ("failed", "timed_out", "canceled", "error")
                or (
                    isinstance(structured.get("exit_code"), int)
                    and structured["exit_code"] != 0
                )
            )
        )
        text = (
            structured.get("output")
            if isinstance(structured, dict) and structured.get("output")
            else json.dumps(structured, indent=2)
        )
        return {
            "content": [{"type": "text", "text": str(text)}],
            "structuredContent": structured,
            "isError": is_error,
        }

    async def call_model(self, arguments: Dict[str, Any]) -> Dict[str, Any]:
        model = _required_string(arguments, "model")
        prompt = _required_string(arguments, "prompt")
        effort = _optional_string(arguments, "effort")
        mode = arguments.get("mode", "read-only")
        if mode == "implementation" and not bool(arguments.get("allow_write", False)):
            raise RouterError(
                "implementation mode requires allow_write=true after explicit "
                "user authorization"
            )

        command = self._base_cli_command() + [
            "--model",
            model,
            "--mode",
            mode,
            "--output-format",
            "json",
            "--cwd",
            str(Path(arguments.get("cwd") or os.getcwd()).expanduser()),
        ]
        if effort is not None:
            command.extend(["--effort", effort])
        if "timeout_seconds" in arguments:
            command.extend(["--timeout", str(arguments["timeout_seconds"])])
        if bool(arguments.get("allow_nested_ultra", False)):
            command.append("--allow-nested-ultra")
        if bool(arguments.get("allow_write", False)):
            command.append("--allow-write")

        async with self.provider_slots:
            return await self._run_router_cli(command, prompt)

    def _base_cli_command(self) -> List[str]:
        cli = Path(__file__).resolve().with_name("call_model.py")
        return [
            sys.executable,
            str(cli),
            "--registry",
            str(self.registry_file),
        ]

    async def _run_router_cli(
        self,
        command: List[str],
        stdin_text: Optional[str] = None,
    ) -> Dict[str, Any]:
        process = await asyncio.create_subprocess_exec(
            *command,
            stdin=asyncio.subprocess.PIPE if stdin_text is not None else None,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            env=self.child_env,
            start_new_session=True,
        )
        try:
            stdout_bytes, stderr_bytes = await process.communicate(
                stdin_text.encode("utf-8") if stdin_text is not None else None
            )
        except asyncio.CancelledError:
            _kill_process_group(process.pid, signal.SIGTERM)
            try:
                await asyncio.wait_for(process.wait(), timeout=2.0)
            except asyncio.TimeoutError:
                _kill_process_group(process.pid, signal.SIGKILL)
                await process.wait()
            raise

        stdout = stdout_bytes.decode("utf-8", errors="replace")
        stderr = stderr_bytes.decode("utf-8", errors="replace")
        try:
            payload = json.loads(stdout)
        except json.JSONDecodeError as exc:
            detail = (stderr or stdout).strip()
            if process.returncode == 2 and detail.startswith("call-models:"):
                raise RouterError(detail.removeprefix("call-models:").strip())
            raise RouterError(
                f"Router CLI returned non-JSON output (exit {process.returncode}): "
                f"{stderr[-2000:] or stdout[-2000:]}"
            ) from exc
        return payload

    async def run(self) -> None:
        loop = asyncio.get_running_loop()
        queue: asyncio.Queue = asyncio.Queue()

        def read_stdin() -> None:
            for line in sys.stdin:
                loop.call_soon_threadsafe(queue.put_nowait, line)
            loop.call_soon_threadsafe(queue.put_nowait, None)

        threading.Thread(target=read_stdin, daemon=True).start()

        while True:
            line = await queue.get()
            if line is None:
                break
            try:
                message = json.loads(line)
            except json.JSONDecodeError:
                await self.error(None, -32700, "Parse error")
                continue
            if not isinstance(message, dict):
                await self.error(None, -32600, "Invalid Request")
                continue

            method = message.get("method")
            if method == "notifications/cancelled":
                request_id = (message.get("params") or {}).get("requestId")
                task = self.pending.get(_request_key(request_id))
                if task is not None:
                    task.cancel()
                continue
            if "id" not in message:
                continue

            key = _request_key(message["id"])
            task = asyncio.create_task(self.handle_request(message))
            self.pending[key] = task

            def remove_pending(_task: asyncio.Task, request_key: str = key) -> None:
                self.pending.pop(request_key, None)

            task.add_done_callback(remove_pending)

        if self.pending:
            await asyncio.gather(*self.pending.values(), return_exceptions=True)


def _request_key(request_id: Any) -> str:
    return json.dumps(request_id, sort_keys=True)


def _required_string(arguments: Dict[str, Any], field: str) -> str:
    value = arguments.get(field)
    if not isinstance(value, str) or not value:
        raise RouterError(f"'{field}' must be a non-empty string")
    return value


def _optional_string(arguments: Dict[str, Any], field: str) -> Optional[str]:
    value = arguments.get(field)
    if value is None:
        return None
    if not isinstance(value, str) or not value:
        raise RouterError(f"'{field}' must be a non-empty string when supplied")
    return value


def _validate_tool_arguments(
    name: Any,
    arguments: Dict[str, Any],
    registry: Dict[str, Any],
) -> None:
    allowed = {
        "call_model": {
            "model",
            "effort",
            "mode",
            "prompt",
            "cwd",
            "timeout_seconds",
            "allow_write",
            "allow_nested_ultra",
        },
        "resolve_model": {"model", "effort", "mode", "caller_runtime"},
        "list_models": set(),
        "routing_policy": set(),
        "doctor": {"model", "check_auth"},
    }
    if name not in allowed:
        raise RouterError(f"Unknown tool: {name}")
    unknown = set(arguments) - allowed[name]
    if unknown:
        raise RouterError(
            f"Unknown argument(s) for {name}: {', '.join(sorted(unknown))}"
        )

    for field in ("allow_write", "allow_nested_ultra", "check_auth"):
        if field in arguments and not isinstance(arguments[field], bool):
            raise RouterError(f"'{field}' must be boolean")
    if "cwd" in arguments:
        _optional_string(arguments, "cwd")
    if name in ("call_model", "resolve_model"):
        model = _required_string(arguments, "model")
        effort = _optional_string(arguments, "effort")
        mode = arguments.get("mode", "read-only")
        if not isinstance(mode, str):
            raise RouterError("'mode' must be a string")
        caller_runtime = (
            _optional_string(arguments, "caller_runtime")
            if name == "resolve_model"
            else None
        )
        resolve_model(
            registry,
            model_id=model,
            effort=effort,
            mode=mode,
            caller_runtime=caller_runtime,
        )
    if name == "call_model":
        _required_string(arguments, "prompt")
    if "timeout_seconds" in arguments:
        value = arguments["timeout_seconds"]
        maximum = float(registry["safeguards"]["max_timeout_seconds"])
        if (
            isinstance(value, bool)
            or not isinstance(value, (int, float))
            or value <= 0
            or value > maximum
        ):
            raise RouterError(
                f"'timeout_seconds' must be a number greater than 0 and at "
                f"most {maximum:g}"
            )


def _kill_process_group(pid: int, signum: int) -> None:
    try:
        os.killpg(pid, signum)
    except ProcessLookupError:
        pass


def main() -> int:
    async def serve() -> None:
        # Construct asyncio primitives only after the running loop exists.
        await McpServer().run()

    try:
        asyncio.run(serve())
        return 0
    except RouterError as exc:
        print(f"call-models MCP: {exc}", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
