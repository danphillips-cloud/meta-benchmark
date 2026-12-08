# Contributing to meta-benchmark

Thanks for looking. This file is the short version of the house rules so a change lands cleanly the first time.

## Before you start

- `main` is protected. Work on a branch and open a pull request.
- Python is stdlib only and supports Python 3.11 through 3.15. Python tests use `unittest` only.
- Go is stdlib only. The module has no dependencies. Do not add one without discussion first.
- No new npm packages. If one is ever approved, pin the exact version.
- Python and Go mirror each other. A behaviour change usually needs both sides, with tests in both suites. CI runs Go on Ubuntu and macOS.

## Run the tests

All suites must pass before a change is done. Add tests for new behaviour.

```sh
go vet ./... && go test ./...
python3 tests/test_tool.py
cd frontend && npm ci && npm test
```

After any frontend change, run `npm run build` and commit the rebuilt `web/app.js`. CI fails if the committed bundle does not match a fresh build. Users never need Node at runtime.

Useful smoke runs that cost nothing:

```sh
./run-muse --provider echo "hi"
go run ./cmd/meta-benchmark --provider echo "hi"
```

## Rules that catch people out

- Never estimate a number. If the log did not record it, the value is empty and the page shows a dash.
- Never read, print, or create `.env` in a patch. It holds API keys and is gitignored for a reason.
- `muse-runs/` holds local run data and is gitignored. Do not commit run output.
- The results server is read-only apart from run deletion. It never uses an API key and binds `127.0.0.1` only. Keep it that way in both `lib/server.py` and `internal/server`.
- If you change the server or the page, bump the `VERSION` constant in both server implementations so launchers restart a stale server instead of reusing it.
- Tests must use random free ports. Never write a test against port 8765.
- Paid paths need care. `--provider anthropic`, `--provider claude-code`, and API-key runs cost the user real money. Default tests and examples to echo or subscription Muse runs.

## Writing

- No em dashes in the README or `docs/`.
- No semicolons in text users see. That includes the README, the results page, and terminal output. Short sentences win.
- Reports and pull request notes stay short. Lead with what changed, then what you tested, then what you did not test.

## Releases

Releases are manual and maintainer-owned. Do not tag, publish, or announce a release in a contribution. A pushed `v*` tag builds and publishes for real through GoReleaser.

## Layout

- `run-muse` and `lib/` are the Python tool. `cmd/` and `internal/` are the Go port that mirrors it.
- `frontend/src` builds into `web/`. `testdata/` holds parser fixtures and golden runs.
- `scripts/live_check.py` drives maintainer live parity checks between the Python and Go implementations.
