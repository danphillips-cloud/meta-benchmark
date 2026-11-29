# Live test results

Copy this file for each pass. Keep one verdict per row. Use only `pass`, `fail`, `error`, `skip`, `manual`, or `not run`.

## Run identity

| Field | Value |
| ----- | ----- |
| Date | |
| Tier | |
| Git commit | |
| Binary version | |
| Binary source | source build or release archive |
| Operator model | |
| Live subject model | |
| Machine | |
| OS and architecture | |
| WSL distro and kernel | |
| Go version | |
| Python version | |
| Muse version | |
| Results directory | |
| Overall verdict | |

## Operator notes

- Candidate came from:
- Human checkpoints handled by:
- Paid providers approved for this pass:
- Anything unusual about login, browser, PATH, or data location:

## Checks

| ID | Tier | Check | Result | Decisive output or evidence |
| -- | ---- | ----- | ------ | --------------------------- |
| ENV-01 | setup | Environment and candidate identity | not run | |
| UNIT-GO | setup | Go vet and test suites | not run | |
| UNIT-PY | setup | Python test suite in isolated copy | not run | |
| ECHO-01 | smoke | Echo pair | not run | |
| XREAD-01 | smoke/core/live | Cross-read recorded data | not run | |
| UI-01 | core | Go server lifecycle and delete | not run | |
| UI-02 | core | Foreign port holder is left alone | not run | |
| SUITE-01 | core | Echo suite pair | not run | |
| COMPARE-01 | core | Echo compare pair | not run | |
| WATCH-01 | core | Watch records an ended fixture session | not run | |
| RETRO-01 | core | Retro imports once and is idempotent | not run | |
| WSL-GUARD-01 | core | WSL Windows binary guard | not run | |
| META-01 | live | Meta minimal pair | not run | |
| META-02 | live | Meta tool pair | not run | |
| META-03 | live | Meta timeout pair | not run | |
| SIGINT-01 | live | SIGINT records an interrupted Meta run | not run | |
| PAID-GATE | paid | Paid provider authorization | not run | |
| PAID-CC-META | paid | Claude Code with a Meta model | not run | |
| PAID-CC-ANTHROPIC | paid | Claude Code with a Claude model and Bash | not run | |
| PAID-API-META | paid | Direct API with a Meta model | not run | |
| PAID-API-CLAUDE | paid | Direct API with a Claude model | not run | |
| PAID-CODEX-TEXT | paid | Codex text task | not run | |
| PAID-CODEX-TOOL | paid | Codex workspace task | not run | |
| MANUAL-BROWSER | core | Browser visual confirmation | not run | |
| MANUAL-CTRL-C | live | Physical Ctrl+C keypress | not run | |
| MANUAL-PAGE-DELETE | core | Delete through the page | not run | |

## Paid run ledger

Record only the runs made for this pass. Copy cost from the recorded report. Do not estimate a missing cost.

| Check | Side | Provider | Model | Status | Recorded cost |
| ----- | ---- | -------- | ----- | ------ | ------------- |
| | Python | | | | |
| | Go | | | | |

## Failures

### CHECK-ID: title

- Command:
- Expected:
- Actual:
- Decisive output:
- Run ID:
- Data or logs preserved at:
- Suspected area, if known:
- Retest needed after fix:

## Manual observations

- Browser:
- Login or account state:
- Physical keypress:
- Page delete:
- Anything the script could not observe:

## Decision

- Pass or fail:
- Accepted residuals:
- Fix commits required before retest:
- Checks to rerun:
- Reviewer:
