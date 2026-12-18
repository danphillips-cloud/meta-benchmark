# Contributing to meta-benchmark

Thanks for looking. This file is the short version of the house rules so a change lands cleanly the first time.

## Before you start

- `main` is protected. Work on a branch and open a pull request.
- Python is stdlib only and supports Python 3.11 through 3.15. Python tests use `unittest` only.
- Go is stdlib only. The module has no dependencies. Do not add one without discussion first.
- No new npm packages. If one is ever approved, pin the exact version.
- Python and Go mirror each other, and the installed Go binary is the route users take. A behaviour change usually needs both sides, with tests in both suites. CI runs Go on Ubuntu and macOS.
- Python is soaking, not growing. It gets critical and safety fixes while the Go binary proves itself, and it goes away in a follow-up change. Don't build new features on the Python side alone.

## Run the tests

All suites must pass before a change is done. Add tests for new behaviour.

```sh
go vet ./... && go test ./...
python3 tests/test_tool.py
cd frontend && npm ci && npm test
```

After any frontend change, run `npm run build` and commit the rebuilt `web/app.js`. CI fails if the committed bundle does not match a fresh build. Users never need Node at runtime.

A useful smoke run that costs nothing:

```sh
go run ./cmd/meta-benchmark --provider echo "hi"
```

Echo calls no model. It still needs the Muse binary installed, because echo is a provider inside Muse itself. Don't run `./run-muse` directly while you work. The launcher loads `.env` at startup, so even `--help` touches real keys when that file is present. Tests use a loader that hides the file, and a real Python launcher run belongs to whoever owns those keys.

## Rules that catch people out

- Never estimate a number. If the log did not record it, the value is empty and the page shows a dash.
- Never read, print, or create `.env` in a patch. It holds API keys and is gitignored for a reason.
- `muse-runs/` holds local run data and is gitignored. Do not commit run output.
- The results server is read-only apart from run deletion. It never uses an API key and binds `127.0.0.1` only. Keep it that way in both `lib/server.py` and `internal/server`.
- If you change the server or the page, bump the `VERSION` constant in both server implementations so launchers restart a stale server instead of reusing it.
- Tests must use random free ports. Never write a test against port 8765.
- Paid paths need care, and the list is longer than it looks. `--provider anthropic`, `--provider claude-code`, `--compare claude` and `--compare custom` bill API keys. `--provider codex` can bill one too when Codex is signed in with an API key, and so can a Muse run on an API-key login. Don't make a paid run unless the person paying asked for that exact run. Default tests and examples to echo or subscription Muse runs, and put the cost warning before the command in docs.

## Writing

- No em dashes in the README or `docs/`.
- No semicolons in text users see. That includes the README, the results page, and terminal output. Short sentences win.
- The README owns install and the first result. The user guide owns how the tool works, the glossary owns definitions, and the prompt gallery owns prompts. Link across rather than repeating a section.
- Every command, flag, port and version in the docs has to match the code. The Go binary's `--help` is safe to run. Read the Python argparse code instead of running that launcher.
- Reports and pull request notes stay short. Lead with what changed, then what you tested, then what you did not test.

## Releases

Releases are manual and maintainer-owned. Do not tag, publish, or announce a release in a contribution. A pushed `v*` tag builds and publishes for real through GoReleaser.

## Layout

- `cmd/` and `internal/` are the Go binary users install. `run-muse` and `lib/` are the Python predecessor it mirrors, kept for the soak.
- `frontend/src` builds into `web/`. `testdata/` holds parser fixtures and golden runs.
- `scripts/live_check.py` drives maintainer live parity checks between the Python and Go implementations. Its runbook is maintainer-local and isn't in this repo, so there's no public guide to running it. Leave it alone in a contribution.
