#!/usr/bin/env python3
"""JSONL integration and cancellation tests for the stdio MCP server."""

from __future__ import annotations

from copy import deepcopy
import json
import os
from pathlib import Path
import queue
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from typing import Optional

ROOT = Path(__file__).resolve().parent.parent
SKILL_DIR = ROOT / "skills" / "call-models"
SCRIPT_DIR = SKILL_DIR / "scripts"
sys.path.insert(0, str(SCRIPT_DIR))

from router_core import ENV_CHAIN_ID, ENV_STATE_DIR, load_registry, model_index

MCP_SERVER = SCRIPT_DIR / "mcp_server.py"
BASE_REGISTRY = SKILL_DIR / "models.json"

FAKE_CLI = """\
#!/usr/bin/env python3
import os
import sys
import time

prompt = sys.stdin.read()
start = "[CALL_MODELS_DELEGATED_TASK_BEGIN]"
end = "[CALL_MODELS_DELEGATED_TASK_END]"
if start + "\\n" in prompt and "\\n" + end in prompt:
    prompt = prompt.split(start + "\\n", 1)[1].rsplit("\\n" + end, 1)[0]
pid_file = os.environ.get("FAKE_PID_FILE")
if pid_file:
    with open(pid_file, "w", encoding="utf-8") as handle:
        handle.write(str(os.getpid()))
if os.environ.get("FAKE_BEHAVIOR") == "slow":
    time.sleep(30)
elif os.environ.get("FAKE_BEHAVIOR") == "delay":
    time.sleep(0.3)
print("MCP FINAL: " + prompt)
"""


def make_registry(base: dict, binary: str) -> dict:
    registry = deepcopy(base)
    model = deepcopy(model_index(registry)["sol"])
    model["id"] = "fake"
    model["display_name"] = "Fake MCP model"
    model["supported_efforts"] = ["low", "high"]
    model["default_effort"] = "high"
    model.pop("native", None)
    model.pop("catalog_slug", None)
    launcher = model["launcher"]
    launcher["binary"] = binary
    launcher["commands"] = {
        mode: [binary, "--effort", "{EFFORT}"]
        for mode in ("read-only", "implementation", "review")
    }
    launcher["output_strategy"] = "stdout"
    registry["models"] = [model]
    registry["tiers"] = {"plan_review": ["fake"], "execution": [], "both": []}
    registry["safeguards"]["max_parallel_per_chain"] = 1
    return registry


class McpProcess:
    def __init__(self, command: list, env: dict) -> None:
        self.process = subprocess.Popen(
            command,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            env=env,
            bufsize=1,
        )
        assert self.process.stdout is not None
        self.messages: queue.Queue = queue.Queue()

        def read_stdout() -> None:
            for line in self.process.stdout:
                self.messages.put(json.loads(line))

        self.reader = threading.Thread(target=read_stdout, daemon=True)
        self.reader.start()

    def send(self, payload: dict) -> None:
        assert self.process.stdin is not None
        self.process.stdin.write(json.dumps(payload) + "\n")
        self.process.stdin.flush()

    def receive(self, timeout: float = 5.0) -> dict:
        return self.messages.get(timeout=timeout)

    def close(self) -> None:
        if self.process.stdin is not None and not self.process.stdin.closed:
            try:
                self.process.stdin.close()
            except BrokenPipeError:
                pass
        try:
            self.process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            self.process.terminate()
            self.process.wait(timeout=5)
        self.reader.join(timeout=1)
        for stream in (
            self.process.stdout,
            self.process.stderr,
        ):
            if stream is not None and not stream.closed:
                stream.close()


class McpServerTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory(prefix="call-models-mcp-")
        self.temp_path = Path(self.temp.name)
        bin_dir = self.temp_path / "bin"
        bin_dir.mkdir()
        fake = bin_dir / "fake-mcp-cli"
        fake.write_text(FAKE_CLI, encoding="utf-8")
        fake.chmod(0o755)

        base = load_registry(BASE_REGISTRY)
        registry = make_registry(base, fake.name)
        registry_path = self.temp_path / "models.json"
        registry_path.write_text(json.dumps(registry), encoding="utf-8")
        env = {
            key: value
            for key, value in os.environ.items()
            if not key.startswith("MODEL_ROUTER_")
        }
        env.update(
            {
                "PATH": str(bin_dir) + os.pathsep + os.environ.get("PATH", ""),
                "MODEL_ROUTER_REGISTRY": str(registry_path),
                ENV_STATE_DIR: str(self.temp_path / "state"),
            }
        )
        self.env = env
        self.server = McpProcess(
            [sys.executable, str(MCP_SERVER)],
            env,
        )

    def tearDown(self) -> None:
        self.server.close()
        self.temp.cleanup()

    def request(
        self,
        request_id: int,
        method: str,
        params: Optional[dict] = None,
    ) -> dict:
        message = {"jsonrpc": "2.0", "id": request_id, "method": method}
        if params is not None:
            message["params"] = params
        self.server.send(message)
        response = self.server.receive()
        self.assertEqual(request_id, response["id"])
        return response

    def test_initialize_and_typed_tool_schemas(self) -> None:
        initialized = self.request(
            1,
            "initialize",
            {
                "protocolVersion": "2025-06-18",
                "capabilities": {},
                "clientInfo": {"name": "test", "version": "1"},
            },
        )
        self.assertEqual(
            "2025-06-18", initialized["result"]["protocolVersion"]
        )
        self.assertIn("explicit model, effort, mode", initialized["result"]["instructions"])

        listed = self.request(2, "tools/list")
        tools = {tool["name"]: tool for tool in listed["result"]["tools"]}
        self.assertEqual(
            {
                "call_model",
                "resolve_model",
                "list_models",
                "routing_policy",
                "doctor",
            },
            set(tools),
        )
        schema = tools["call_model"]["inputSchema"]
        self.assertEqual(["fake"], schema["properties"]["model"]["enum"])
        self.assertEqual(
            ["high", "low"], schema["properties"]["effort"]["enum"]
        )
        self.assertFalse(schema["additionalProperties"])

    def test_resolve_and_call_model_return_structured_content(self) -> None:
        resolved = self.request(
            3,
            "tools/call",
            {
                "name": "resolve_model",
                "arguments": {
                    "model": "fake",
                    "effort": "low",
                    "mode": "review",
                    "caller_runtime": "codex",
                },
            },
        )
        self.assertEqual("low", resolved["result"]["structuredContent"]["effort"])

        called = self.request(
            4,
            "tools/call",
            {
                "name": "call_model",
                "arguments": {
                    "model": "fake",
                    "effort": "high",
                    "mode": "read-only",
                    "prompt": "hello",
                    "cwd": str(self.temp_path),
                },
            },
        )
        result = called["result"]
        self.assertFalse(result["isError"])
        self.assertEqual("MCP FINAL: hello", result["content"][0]["text"])
        self.assertEqual("succeeded", result["structuredContent"]["status"])

        called_again = self.request(
            5,
            "tools/call",
            {
                "name": "call_model",
                "arguments": {
                    "model": "fake",
                    "prompt": "again",
                    "cwd": str(self.temp_path),
                },
            },
        )
        self.assertNotEqual(
            result["structuredContent"]["chain_id"],
            called_again["result"]["structuredContent"]["chain_id"],
        )

        policy = self.request(
            6,
            "tools/call",
            {"name": "routing_policy", "arguments": {}},
        )
        self.assertIn(
            "money_path_overlay", policy["result"]["structuredContent"]
        )

    def test_nested_mcp_server_preserves_inherited_chain(self) -> None:
        self.server.close()
        self.server = McpProcess(
            [sys.executable, str(MCP_SERVER)],
            dict(self.env, **{ENV_CHAIN_ID: "inherited-chain"}),
        )
        chain_ids = []
        for request_id in (41, 42):
            called = self.request(
                request_id,
                "tools/call",
                {
                    "name": "call_model",
                    "arguments": {
                        "model": "fake",
                        "prompt": str(request_id),
                        "cwd": str(self.temp_path),
                    },
                },
            )
            chain_ids.append(
                called["result"]["structuredContent"]["chain_id"]
            )
        self.assertEqual(["inherited-chain", "inherited-chain"], chain_ids)

    def test_independent_root_calls_do_not_exhaust_inherited_chain_budget(self) -> None:
        chain_ids = set()
        for request_id in range(501, 511):
            called = self.request(
                request_id,
                "tools/call",
                {
                    "name": "call_model",
                    "arguments": {
                        "model": "fake",
                        "prompt": str(request_id),
                        "cwd": str(self.temp_path),
                    },
                },
            )
            self.assertIn("result", called, called)
            self.assertFalse(called["result"]["isError"])
            chain_ids.add(called["result"]["structuredContent"]["chain_id"])
        self.assertEqual(10, len(chain_ids))

    def test_implementation_requires_explicit_allow_write(self) -> None:
        response = self.request(
            5,
            "tools/call",
            {
                "name": "call_model",
                "arguments": {
                    "model": "fake",
                    "mode": "implementation",
                    "prompt": "change files",
                },
            },
        )
        self.assertEqual(-32602, response["error"]["code"])
        self.assertIn("allow_write=true", response["error"]["message"])

    def test_cancellation_terminates_running_call(self) -> None:
        self.server.close()
        self.server = McpProcess(
            [sys.executable, str(MCP_SERVER)],
            dict(
                self.env,
                FAKE_BEHAVIOR="slow",
                FAKE_PID_FILE=str(self.temp_path / "provider.pid"),
            ),
        )
        self.server.send(
            {
                "jsonrpc": "2.0",
                "id": 99,
                "method": "tools/call",
                "params": {
                    "name": "call_model",
                    "arguments": {
                        "model": "fake",
                        "prompt": "wait",
                        "cwd": str(self.temp_path),
                    },
                },
            }
        )
        pid_file = self.temp_path / "provider.pid"
        deadline = time.monotonic() + 3
        while not pid_file.exists() and time.monotonic() < deadline:
            time.sleep(0.02)
        self.assertTrue(pid_file.exists())
        provider_pid = int(pid_file.read_text(encoding="utf-8"))
        started = time.monotonic()
        self.server.send(
            {
                "jsonrpc": "2.0",
                "method": "notifications/cancelled",
                "params": {"requestId": 99, "reason": "test"},
            }
        )
        self.server.send(
            {"jsonrpc": "2.0", "id": 100, "method": "ping", "params": {}}
        )
        response = self.server.receive(timeout=5)
        self.assertEqual(100, response["id"])
        self.assertLess(time.monotonic() - started, 4)
        deadline = time.monotonic() + 4
        alive = True
        while alive and time.monotonic() < deadline:
            try:
                os.kill(provider_pid, 0)
            except ProcessLookupError:
                alive = False
                break
            time.sleep(0.05)
        self.assertFalse(alive, "cancelled provider process is still alive")

    def test_concurrent_requests_respect_server_parallel_limit(self) -> None:
        self.server.close()
        self.server = McpProcess(
            [sys.executable, str(MCP_SERVER)],
            dict(self.env, FAKE_BEHAVIOR="delay"),
        )
        started = time.monotonic()
        for request_id in (201, 202):
            self.server.send(
                {
                    "jsonrpc": "2.0",
                    "id": request_id,
                    "method": "tools/call",
                    "params": {
                        "name": "call_model",
                        "arguments": {
                            "model": "fake",
                            "prompt": str(request_id),
                            "cwd": str(self.temp_path),
                        },
                    },
                }
            )
        responses = [self.server.receive(timeout=5) for _ in range(2)]
        self.assertEqual({201, 202}, {response["id"] for response in responses})
        for response in responses:
            self.assertIn("result", response, response)
        self.assertTrue(
            all(not response["result"]["isError"] for response in responses)
        )
        self.assertGreaterEqual(time.monotonic() - started, 0.5)

    def test_parse_and_method_errors_remain_valid_jsonrpc(self) -> None:
        assert self.server.process.stdin is not None
        self.server.process.stdin.write("{bad json\n")
        self.server.process.stdin.flush()
        parse_error = self.server.receive()
        self.assertEqual(-32700, parse_error["error"]["code"])

        unknown = self.request(6, "not/a/method")
        self.assertEqual(-32601, unknown["error"]["code"])

        bad_arguments = self.request(
            7,
            "tools/call",
            {
                "name": "call_model",
                "arguments": {
                    "model": "fake",
                    "prompt": "test",
                    "allow_write": "yes",
                    "unexpected": True,
                },
            },
        )
        self.assertEqual(-32602, bad_arguments["error"]["code"])

        invalid_effort = self.request(
            8,
            "tools/call",
            {
                "name": "call_model",
                "arguments": {
                    "model": "fake",
                    "effort": "ultra",
                    "prompt": "test",
                },
            },
        )
        self.assertEqual(-32602, invalid_effort["error"]["code"])
        self.assertIn("does not support", invalid_effort["error"]["message"])

        cwd_file = self.temp_path / "not-a-directory"
        cwd_file.write_text("file", encoding="utf-8")
        invalid_cwd = self.request(
            9,
            "tools/call",
            {
                "name": "call_model",
                "arguments": {
                    "model": "fake",
                    "prompt": "test",
                    "cwd": str(cwd_file),
                },
            },
        )
        self.assertEqual(-32602, invalid_cwd["error"]["code"])
        self.assertIn(
            "Working directory does not exist",
            invalid_cwd["error"]["message"],
        )
        self.assertNotIn(
            "non-JSON output", invalid_cwd["error"]["message"]
        )


if __name__ == "__main__":
    unittest.main(verbosity=2)
