# Contributing to System 1 Pathfinder

Thanks for your interest! This is a small research-oriented project, so the most useful contributions are focused bug fixes, documentation improvements, tests, and compatibility fixes.

## Before you start

- Search existing issues first. For anything beyond a small fix, **open an issue** describing the problem or proposal before writing code.
- Keep the scope tight: one concern per pull request.

## Development setup

```powershell
# Python 3.10+ (standard library only - no runtime dependencies)
pip install -e .
$env:PYTHONPATH = "src"
py -m unittest discover -s experiments -p "test_*.py" -v
```

CI also runs the controlled synthetic verification and CLI smoke tests on Python 3.10 / 3.12 / 3.13.

## Coding standards

- **Standard library only** for runtime code (Python 3.10+). Do not add dependencies.
- PEP 8, type hints, and docstrings for public functions and classes.
- Use the `logging` module instead of `print` in library code.
- Keep the existing Japanese/English documentation style of the file you edit.

## Tests

- Add or update `unittest.TestCase` tests for any behavior change (`experiments/test_*.py`).
- All tests must pass before a pull request is reviewed.

## Data and privacy rules

- **Never** commit real IP addresses, personal absolute paths (`C:\Users\...`, `/home/...`), `file://` links, email addresses, or API keys/tokens. Use placeholders or environment variables.
- Local settings belong in `.env` (already gitignored).
- **Do not modify the primary experiment JSONs** (`experiments/phase5_*`, `phase6_*`, `v031_*`, `v032_gemini_decision_*`). Save new results to new files.

## Pull request process

1. Fork the repository and create a topic branch.
2. Make the change, with tests and docs where relevant.
3. Fill in the PR template (summary, why, test commands).
4. CI must be green. Pull requests are squash-merged.
5. AI-assisted contributions are welcome, but they must include a human-readable description, tests, and reproduction steps.

## License

This project is MIT licensed. By submitting a pull request you agree that your contribution is licensed under the same MIT license.
