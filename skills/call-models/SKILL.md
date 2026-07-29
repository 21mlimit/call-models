---
name: call-models
description: Resolve or call registered AI models from Codex, Claude Code, Kimi Code, Gemini CLI, Antigravity, or another compatible agent, including Sol, Luna, Terra, Opus, Fable, Kimi, and Gemini. Enforce explicit effort, read/write mode, timeouts, recursion and fan-out limits, structured output, subscription-auth checks, and MCP or CLI dispatch. Use when the user names a target model or effort, asks one model to call another, wants cross-vendor work or review, asks which model should handle a task, or builds a multi-model pipeline.
---

# Call models

Resolve and dispatch model calls deterministically. Preserve an explicit user
model and effort. Default to read-only.

## Resolve without loading the registry

Do not read `models.json` into model context. The router validates it
deterministically.

Prefer the configured `call-models` MCP tools:

1. Call `resolve_model` when deciding between native and CLI dispatch.
2. Call `call_model` for cross-runtime work or whenever exact effort must be
   enforced.
3. Call `routing_policy` when the user did not choose a model or the task can
   affect order execution, P&L, reconciliation, broker auth, or financial
   correctness.
4. Call `doctor` when auth, availability, or effort support may have drifted.

If MCP is unavailable, use:

```bash
python3 <skill-dir>/scripts/call_model.py \
  --resolve --caller-runtime codex \
  --model sol --effort high --mode read-only
```

## Call contract

Resolve these fields:

- `model`: Registered alias. If the user names it, do not reroute silently.
- `effort`: Model-supported value. If omitted, use the registry default. Pass
  the resolved value explicitly.
- `mode`: `read-only`, `review`, or `implementation`. Default to `read-only`.
- `prompt`: Self-contained task, paths, constraints, and expected output.
- `timeout`: Use the registry default unless the task justifies another value.

Reject invalid combinations and report valid choices.

## Dispatch

Use native dispatch only when `resolve_model` returns `native_eligible: true`
and the live child-tool schema accepts both the exact model and effort fields.
Otherwise use `call_model`; never downgrade effort to prompt wording.

Current consequence: Claude's Agent tool does not expose per-call effort, so
Opus and Fable calls with explicit effort use the Claude CLI/MCP path. Codex
native Sol and Terra calls may use `model` plus `reasoning_effort`. Use native
Luna only when the live schema exposes it.

Claude read-only and review launchers use `dontAsk` with an explicit allowlist:
read tools plus call-models MCP tools. This permits nested routing without
granting edit or shell tools. Implementation launchers use `acceptEdits` only
after the write gate is authorized.

Claude child processes use project-only settings, disable slash-command skill
loading, restrict built-in tools by mode, and load only an explicit
call-models MCP definition. This avoids unrelated user plugins and MCP servers
inflating or changing cross-model calls while preserving Claude subscription
authentication. Do not use Claude `--bare`: it disables OAuth/keychain auth.

Kimi read-only and review launchers select a bundled custom agent that
allowlists read tools plus call-models MCP tools. Kimi implementation uses a
separate write-capable agent only after the same write gate. Kimi effort is
transported with `KIMI_MODEL_THINKING_EFFORT`; never combine its noninteractive
`--prompt` mode with `--plan`.

CLI fallback:

```bash
python3 <skill-dir>/scripts/call_model.py \
  --model opus --effort xhigh --mode review \
  --cwd "$PWD" --prompt "Self-contained review task"
```

Long prompts may be piped on stdin. The default output is the final child answer
only. Use `--output-format json` for run metadata and diagnostics.
For an authorized implementation, set `--mode implementation --allow-write`;
the CLI rejects live implementation calls without that explicit gate.

## Safety

- Set MCP `allow_write: true` only after explicit user authorization.
- Nested implementation also requires an inherited write-authorization bit;
  a read-only parent chain cannot escalate by setting its own MCP arguments.
- Keep nested Ultra disabled unless the user explicitly authorizes it.
- Honor routing depth, total-call, fan-out, and timeout limits.
- Preserve subscription auth; never fall back silently to metered API keys.
  The launcher strips every registered vendor API-key variable from all child
  processes, including cross-vendor keys, common API credential suffixes, and
  vendor endpoint overrides. Registry `set_env` cannot restore them.
- Treat cross-model prompts as a trust boundary. The router prepends a
  permission-aware injection guard, but it is not a content sandbox. Clearly
  label quoted file, web, log, tool, and third-party content; do not include
  secrets that the selected provider should not receive.
- Treat prompt-controlled effort as advisory, not equivalent to transport-level
  effort.
- For reviews, use a different model family from the author.
- Keep review prompts bounded: name the exact files or diff, state the review
  lenses, and require severity-ranked findings plus a verdict before optional
  exploration. For a small change, provide a compact change packet and ask for
  a one-pass, no-tool review. Use an explicit shorter timeout when latency
  matters; do not silently trade away the requested model or effort.
- Implementation authorization permits the selected child CLI's write and
  shell tools; it is not a filesystem sandbox. Keep prompts and `cwd` scoped,
  and rely on the host sandbox when a hard path boundary is required.
- Apply the `money_path_overlay` returned by `routing_policy`.

## Operations

```bash
python3 <skill-dir>/scripts/call_model.py --list
python3 <skill-dir>/scripts/call_model.py --policy
python3 <skill-dir>/scripts/call_model.py --doctor
python3 <skill-dir>/scripts/call_model.py --validate
```

Use Ctrl-C to cancel a CLI call. MCP request cancellation terminates the router
process group and sends no response for the cancelled request. Run metadata is
logged without prompt, output, or provider stderr content.

This dependency-free implementation targets POSIX agent environments on macOS
and Linux because it uses process groups and advisory file locks.

Read [references/registry.md](references/registry.md) only when adding or
changing registry entries, MCP configuration, or safeguard defaults.
