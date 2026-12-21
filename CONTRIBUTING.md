# Contributing to meta-benchmark

Thanks for looking. This file is the short version of the house rules so a change lands cleanly the first time.

## Before you start

- `main` is protected. Work on a branch and open a pull request.
- Go is stdlib only. The module has no dependencies. Do not add one without discussion first.
- No new npm packages. If one is ever approved, pin the exact version.
- CI runs Go on Ubuntu and macOS, with the race detector on Ubuntu.

## Run the tests

All suites must pass before a change is done. Add tests for new behaviour.

```sh
go vet ./... && go test ./...
cd frontend && npm ci && npm test
```

After any frontend change, run `npm run build` and commit the rebuilt `web/app.js`. CI fails if the committed bundle does not match a fresh build. Users never need Node at runtime.

A useful smoke run that costs nothing:

```sh
RUN_MUSE_NO_UI=1 go run ./cmd/meta-benchmark --provider echo "hi"
```

Echo calls no model. It still needs the Muse binary installed, because echo is a provider inside Muse itself. Run it from a scratch folder. A run in the repo root picks up real keys from `.env` and writes into real run history, and neither belongs in a patch. Keep the page off too, or the smoke run will take over the real results server and point it at your scratch folder.

## Rules that catch people out

- Never estimate a number. If the log did not record it, the value is empty and the page shows a dash.
- Never read, print, or create `.env` in a patch. It holds API keys and is gitignored for a reason.
- `muse-runs/` holds local run data and is gitignored. Do not commit run output.
- The results server is read-only apart from run deletion. It never uses an API key and binds `127.0.0.1` only. Keep `internal/server` that way.
- If you change the server or the page, bump `Version` in `internal/server/server.go` so launchers restart a stale server instead of reusing it.
- Tests must use random free ports. Never write a test against port 8765. Give any test that touches the server lifecycle its own `StateDir`, or set `META_BENCHMARK_STATE_DIR`, so it can't reach the real per-port record in your cache folder.
- Paid paths need care, and the list is longer than it looks. `--provider anthropic`, `--provider claude-code`, `--compare claude` and `--compare custom` bill API keys. `--provider codex` can bill one too when Codex is signed in with an API key, and so can a Muse run on an API-key login. Don't make a paid run unless the person paying asked for that exact run. Default tests and examples to echo or subscription Muse runs, and put the cost warning before the command in docs.

## Dependencies

Go uses its standard library only, and the page carries React, React Router, and esbuild. A new library has to replace substantially more than it adds, and the standard library or the platform has to genuinely fall short first. The publisher should be the project itself rather than a lookalike name, with a provenance attestation where the registry supports one. Keep the transitive tree small enough to read, and question anything that runs an install script. Pin the exact version, keep the lockfile integrity hashes, and run an audit before adopting. Nothing new gets near API keys, run data, or the network unless that's the job it was hired for.

Actions pin to full commit SHAs, and Dependabot proposes updates weekly with a seven day cooldown. Security updates don't wait for the cooldown. Review a Dependabot pull request like any other change. A frontend one still needs the rebuilt bundle and the server version bump.

## Writing

- No em dashes in the README or `docs/`.
- No semicolons in text users see. That includes the README, the results page, and terminal output. Short sentences win.
- The README owns install and the first result. The user guide owns how the tool works, the glossary owns definitions, and the prompt gallery owns prompts. Link across rather than repeating a section.
- Every command, flag, port and version in the docs has to match the code. The binary's `--help` is safe to run.
- Reports and pull request notes stay short. Lead with what changed, then what you tested, then what you did not test.

## Releases

Releases are manual and maintainer-owned. Do not tag, publish, or announce a release in a contribution. A pushed `v*` tag builds and publishes for real through GoReleaser.

## Layout

- `cmd/` and `internal/` are the Go binary users install.
- `frontend/src` builds into `web/`. `testdata/` holds parser fixtures and golden runs.
- `scripts/make_golden.go` regenerates the golden fixtures. Run it only after a deliberate contract change.
