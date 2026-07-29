# Registry and MCP reference

## Contents

- Registry entry contract
- Command templates
- Effort and native capability
- Safeguards and state
- MCP tools
- Validation

## Registry entry contract

Keep model-specific facts in `models.json`. Each model needs identity, vendor
family, supported/default effort, tier, routing tags, and one constrained CLI
launcher.

Use `native.supports_explicit_effort: false` when a native child tool cannot
transport effort. Do not represent prompt pacing as native effort.

Launcher fields:

- `binary`: Executable name.
- `prompt_transport`: `stdin` or `argument`.
- `prompt_visibility`: `stdin` or `process-args`.
- `effort_control`: `transport` or `prompt`.
- `output_strategy`: `stdout` or `claude_json`.
- `commands`: argv arrays for `read-only`, `implementation`, and `review`.
- `set_env`: Optional non-secret child environment values. Placeholders are
  expanded without a shell; `{PROMPT}` is forbidden.
- `unset_env`: Metered API-key variables removed before launch.

`metered_api_key_env` is the global denylist. Every child loses every variable
in that list, regardless of target vendor, so nested cross-vendor calls cannot
inherit a metered credential.
The core also removes environment names ending in `API_KEY`, `API_TOKEN`, or
`AUTH_TOKEN`, plus registered vendor `*_BASE_URL` overrides. `set_env` cannot
reintroduce those names, alter `MODEL_ROUTER_*`, or replace process-control
variables such as `PATH`, `HOME`, loader hooks, or language runtime paths.

## Command templates

Templates are argv arrays and never shell strings. Supported placeholders:

- `{EFFORT}`
- `{PROMPT}`
- `{CWD}`
- `{ROUTER_DIR}`
- `{PYTHON}`

Use `{PROMPT}` only for argument transport. Stdin launchers receive prompt text
separately. Prefer stdin because arguments may be visible to same-user process
inspection.

Transport-level effort may appear in either a command token or `set_env`.
Kimi uses `KIMI_MODEL_THINKING_EFFORT={EFFORT}`, which its provider sends as
`thinking.effort` on the wire. Its noninteractive mode uses automatic
permissions, so Kimi launchers must select the bundled least-privilege custom
agent rather than combining the incompatible `--plan` and `--prompt` flags.
Kimi Code 0.29.1 has no per-invocation strict-MCP flag. Its user MCP file may
therefore initialize unrelated configured servers, although the bundled agents
expose only `mcp__call-models__*` to the model. Treat third-party MCP server
initialization as a residual prompt-injection surface and keep that user config
trusted.

## Effort and native capability

`supported_efforts` lists accepted values for the registered transport. Keep
`default_effort` inside that list. `doctor` compares OpenAI entries against the
local Codex model catalog.

Native dispatch remains schema-dependent. Even if a registry entry is native to
the caller runtime, require the current tool to expose the exact model and an
effort field.

The `opus` alias is intentionally pinned in its launcher commands to
`claude-opus-4-8` and defaults to `xhigh`. Keep the native capability model as
`opus` for Claude Agent-tool discovery, but do not use native dispatch for this
route because the native tool cannot transport the required per-call effort.

## Safeguards and state

`safeguards` controls:

- Default and maximum timeout.
- Maximum routing depth.
- Maximum calls in one inherited chain.
- Maximum simultaneous calls in one chain.
- Nested Ultra policy.
- Stale-chain TTL.

The launcher propagates chain ID, depth, and remaining-call environment values.
When writable state is available, it also uses locked chain files to enforce
shared call and fan-out limits. Independent top-level MCP calls start fresh
chains; a nested MCP server inherits the parent chain environment, so recursive
calls share its depth and total-call budget. Each MCP server caps concurrent
provider subprocesses with a semaphore. State is owner-only (`0700`
directories, `0600` files), and stale chain records are pruned. Metadata logs
omit prompt, output, and provider stderr content.

## MCP tools

The dependency-free JSONL stdio server exposes:

- `call_model`
- `resolve_model`
- `list_models`
- `routing_policy`
- `doctor`

`call_model` requires `allow_write: true` for implementation mode. MCP request
cancellation terminates the subprocess group without sending a response for the
cancelled request.

Claude read-only/review argv templates use `dontAsk` and allowlist `Read`,
`Glob`, `Grep`, and the five call-models MCP tools. Their implementation
templates use `acceptEdits`. Independently, `MODEL_ROUTER_WRITE_AUTHORIZED`
propagates a hard chain-level write boundary, so an allowlisted nested
`call_model` cannot escalate a read-only parent into implementation mode.
They also use project-only settings, disable slash-command skills, explicitly
restrict built-in tools by mode, and use `--strict-mcp-config` with only the
canonical router server. Do not use `--bare`, because current Claude CLI
versions disable OAuth/keychain authentication in that mode.

Configure all three clients to run:

```text
/usr/bin/python3 <canonical-skill-dir>/scripts/mcp_server.py
```

Install one canonical Codex copy, symlink Claude to it, keep recoverable
backups, and optionally replace the Codex, Claude, and Kimi MCP entries. Kimi
has no noninteractive MCP subcommand, so the installer atomically merges only
the `call-models` entry into `$KIMI_CODE_HOME/mcp.json` (default
`~/.kimi-code/mcp.json`) while preserving other servers:

```bash
python3 scripts/install.py --configure-mcp
```

The Kimi merge uses an owner-only cooperative lock, an owner-only same-directory
temporary file, and atomic replacement. Avoid editing `mcp.json` in Kimi's
interactive config UI during installation because Kimi does not share the
installer's lock.

## Validation

Run:

```bash
python3 scripts/call_model.py --validate
python3 scripts/test_call_model.py
python3 scripts/test_mcp_server.py
python3 scripts/test_install.py
python3 <skill-creator-dir>/scripts/quick_validate.py .
```
