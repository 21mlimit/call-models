# Contributing

Contributions are welcome. Keep the installed skill compact and deterministic.

## Development

Use Python 3.9 or newer. The runtime has no third-party Python dependencies.

```bash
python3 scripts/check_package.py
python3 -m unittest discover \
  -s tests -p 'test_*.py' -v
```

## Adding or changing a model

1. Read `skills/call-models/references/registry.md`.
2. Update `skills/call-models/models.json`.
3. Add coverage for every supported effort and mode.
4. Run the package check and full test suite.
5. Run `call_model.py --doctor --model <alias>` against a real authenticated
   provider before claiming live support.

Never add API keys, access tokens, provider cookies, or machine-specific
absolute paths. Preserve explicit user choices and the write-authorization
gate.
