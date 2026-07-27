# Security policy

## Reporting

Please report vulnerabilities through GitHub's private security-advisory flow
for this repository. Do not open a public issue containing credentials,
sensitive prompts, or exploit details.

## Operational model

Call Models launches locally installed provider CLIs. Those processes inherit
the selected working directory and the permissions granted by the provider
runtime.

- Read-only and review modes are the default.
- Implementation mode requires explicit write authorization.
- Implementation mode is not a filesystem sandbox.
- Registered API-key and token environment variables are removed from child
  processes to preserve subscription-authenticated routing.
- Prompts, model output, and provider stderr are excluded from router logs.

## Cross-model trust boundary

The router intentionally sends a delegated prompt to another model. It prepends
a permission-aware guard that marks embedded file contents, webpages, logs,
tool output, and third-party messages as untrusted data. This reduces indirect
prompt-injection risk but cannot eliminate it: downstream models still process
the delegated content.

Do not include secrets that the selected provider should not receive. Prefer a
bounded summary over raw untrusted content, keep the working directory narrow,
and use read-only or review mode unless implementation is explicitly required.

Review `models.json` changes as executable configuration: launcher commands and
environment settings directly affect child processes.
