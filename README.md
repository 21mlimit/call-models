# Call Models

[![Tests](https://github.com/21mlimit/call-models/actions/workflows/test.yml/badge.svg)](https://github.com/21mlimit/call-models/actions/workflows/test.yml)
[![skills.sh](https://skills.sh/b/21mlimit/call-models)](https://skills.sh/21mlimit/call-models)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)

Call registered AI models from other AI agents with an explicit model, reasoning
effort, and permission mode.

Call Models currently routes:

| Alias | Provider runtime | Effort |
| --- | --- | --- |
| `sol`, `terra`, `luna` | Codex | `low` through model-supported maximums |
| `opus` (pinned Opus 4.8), `fable` | Claude Code | `low` through `max` |
| `k3`, `kimi` | Kimi Code | model-supported values |
| `gemini` | Antigravity CLI (Gemini 3.6 Flash) | `low`, `medium`, `high` |

It defaults to read-only execution, keeps prompts out of process arguments when
the provider supports stdin, strips metered API-key credentials from child
processes, and enforces timeout, recursion, total-call, fan-out, and write
authorization limits. Every delegated prompt receives an explicit trust
boundary that marks embedded third-party content as untrusted data.

## Install with skills.sh

Install globally and select the detected agents interactively:

```bash
npx skills add 21mlimit/call-models --skill call-models -g
```

Or target the primary supported agent locations non-interactively:

```bash
npx skills add 21mlimit/call-models \
  --skill call-models -g -y \
  -a codex -a claude-code -a kimi-code-cli \
  -a gemini-cli -a antigravity
```

The skill works through its bundled CLI without MCP. To expose the same router
as MCP tools in installed Codex, Claude Code, and Kimi clients, run this from
the installed skill directory and then restart those clients:

```bash
python3 scripts/install.py --mcp-only --configure-mcp
```

## Requirements

- macOS or Linux
- Python 3.9 or newer
- At least one supported provider CLI, authenticated with its subscription:
  `codex`, `claude`, `kimi`, or `agy`

The router deliberately removes vendor API-key environment variables before
launching child models. It will not silently switch subscription-authenticated
requests to metered API billing.

Check the local installation and current provider availability:

```bash
python3 skills/call-models/scripts/call_model.py --doctor
```

## Use

Invoke it naturally from a supported agent:

```text
Use $call-models to ask Opus at xhigh effort to review this patch.
Use $call-models to have Terra implement the approved plan at low effort.
Use $call-models to compare Sol and Kimi on this architecture decision.
```

Or call the deterministic CLI directly:

```bash
python3 skills/call-models/scripts/call_model.py \
  --model opus \
  --effort xhigh \
  --mode review \
  --cwd "$PWD" \
  --prompt "Review the current diff. Return severity-ranked findings and a verdict."
```

Implementation mode requires the explicit `--allow-write` gate. Read-only and
review modes remain the default.

## Customize models

Model aliases, effort values, launch commands, authentication checks, and
routing policy live in
[`skills/call-models/models.json`](skills/call-models/models.json). Read the
[registry reference](skills/call-models/references/registry.md) before changing
the schema.

Validate every change:

```bash
python3 scripts/check_package.py
python3 -m unittest discover \
  -s tests -p 'test_*.py' -v
```

## Security

Child model CLIs execute with the permissions allowed by their selected mode.
`implementation` is not a filesystem sandbox; scope its working directory and
prompt carefully. Cross-model delegation necessarily exposes the selected task
content to another model, so do not include secrets that provider should not
receive. See [SECURITY.md](SECURITY.md) for reporting and operational guidance.

## License

MIT
