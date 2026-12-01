# Two-machine live testing

I use two machines for release checks that local unit tests cannot prove. The Mac plans the checks and reviews the evidence. WSL on Windows runs the checks in a real Linux environment and returns the evidence. The plan truth is the same on both sides. The evidence decides the result.

## Roles

The Mac session owns the candidate commit, the test packet, failure triage, fixes, and the final call. It does not claim a WSL result it did not see.

The WSL session owns execution only. It pulls the exact commit, runs the packet, preserves raw output, and reports failures without improvising fixes. It stops for me at login, billing, browser, and physical keypress checks.

I stay in the loop for account access and paid runs. No agent approves spending or signs in as me.

## Ground rules

Use a scratch root for every run. The harness creates isolated Python and Go data homes under that root. It never points destructive tests at an existing `muse-runs` directory.

Do not read or print `.env`. Do not echo API keys. The harness records whether known secret variables exist. It never records their values.

Stop expanding the run after the first real failure in a tier. Preserve `results.json`, `summary.md`, and the command logs. Send them back for diagnosis before changing code on either machine.

Do not commit or push from the WSL checkout during a test pass. The Mac side owns code changes.

## Do it live

Follow these steps in order. Stop at a step if its expected output does not match. Do not skip ahead and call the result one pass.

### Step 0: Mac publishes the packet

The Mac session freezes the candidate, commits the test packet, and pushes the branch. It gives you the branch name and expected commit SHA. Do not start from an older WSL checkout. The evidence has to name the exact code under test.

### Step 1: Open Ubuntu in WSL2

Install WSL2 and Ubuntu from [Microsoft Learn](https://learn.microsoft.com/en-us/windows/wsl/wsl2-install) if they are not installed yet. Work from the Ubuntu shell, not PowerShell.

### Step 2: Get the exact commit

Stay under the Linux home directory. Do not use a checkout under `/mnt/c`.

If you do not have the clone yet, create it:

```sh
cd ~
git clone https://github.com/danphillips-cloud/meta-benchmark.git
cd meta-benchmark
```

If the clone already exists, update it:

```sh
cd ~/meta-benchmark
git fetch origin
```

Then move to the packet branch and print the commit:

```sh
git switch test/live-parity-packet
git pull --ff-only
git rev-parse HEAD
```

Stop here if that SHA does not match the one the Mac session gave you.

### Step 3: Check the tools

Install Go 1.27 or newer inside WSL if `go version` does not work. Install the Linux build of Muse inside WSL from [Meta's Muse docs](https://dev.meta.ai/docs/muse-code.md) if `muse --version` does not work.

Run these three checks before starting the operator session:

```sh
go version
python3 --version
muse --version
```

For a tagged release candidate, install the published binary with the repository installer. For an unreleased branch, let the harness build the candidate from source.

### Step 4: Sign in and start Ember

Start Muse from the clone root. Complete workspace trust and sign-in yourself.

Use the small Ember model for the test-operator session. The script does the detailed work. The operator mainly runs commands and reports evidence.

```sh
muse --model muse-ember-1.0
```

Choose the model in that launch command. The prompt in Step 5 does not switch the model for a session that is already running. If Muse is already open on another model, exit it and start again with the command above. Use a larger model only when a failure needs diagnosis beyond the script output.

### Step 5: Paste this into the WSL Muse session

```text
You are the WSL test operator for meta-benchmark.

Read docs/live-testing.md in full before running anything. Confirm the current branch and git rev-parse HEAD first. Follow the runbook exactly. Do not improvise tests or fixes.

Run the tier I name with scripts/live_check.py. Use a fresh scratch work root under /tmp for this pass. Never point a destructive check at an existing muse-runs directory. Never read or print .env. Never print an API key or token. Do not edit source code. Do not commit or push.

Stop and ask me at login, browser confirmation, physical keypress, and paid-run approval checkpoints. Do not start a paid provider run unless the command I approve includes the paid tier and the exact providers for this pass.

Return the generated summary table verbatim. Name every failure with its check ID and the decisive output line. Tell me the results directory and the exact commit tested. Mark anything you could not directly observe as manual or not run.
```

### Step 6: Name the tier and let it run

Now tell the operator exactly which tier to run. Use a short instruction such as `Run smoke now` or `Run core now`.

The operator runs the harness self-test first, then the matching command in the tier section below. You only step in when it stops for sign-in, browser confirmation, a physical keypress, or paid-run approval. Answer that checkpoint only. Do not broaden the pass mid-run.

### Step 7: Bring the evidence back to the Mac

When the tier finishes, paste the generated summary table into the Mac session. Include the exact commit SHA, the results directory, and every failed check ID. The full return list is under Return trip below.

### Step 8: Mac reviews, fixes, and WSL retests

Wait for the Mac session to review the evidence. If it pushes a fix, go back to Step 2, pull that exact new commit, and rerun the failed tier plus smoke. Do not retest a moving branch and call it the same pass.

## Check the harness first

Run this before spending subscription usage. It exercises the comparison and redaction helpers without calling a provider.

```sh
python3 scripts/live_check.py --self-test
```

## Run a tier

Every command writes `results/results.json`, `results/summary.md`, and one log per external command.

Smoke covers identity, the echo pair, and cross-reads:

```sh
python3 scripts/live_check.py \
  --tier smoke \
  --work-root /tmp/meta-benchmark-live-smoke
```

Core adds server lifecycle, a foreign port holder, an echo suite, echo compare, watch, retro, and the WSL guard staging point:

```sh
python3 scripts/live_check.py \
  --tier core \
  --work-root /tmp/meta-benchmark-live-core
```

Live adds subscription Meta work, timeout, and programmatic SIGINT. It spends plan allowance. Its Meta subject runs use `muse-ember-1.0` by default because these cases test the runner plumbing rather than model quality. Override that subject only when the model itself is the thing under test:

```sh
python3 scripts/live_check.py \
  --tier live \
  --work-root /tmp/meta-benchmark-live-run
```

Paid adds the direct provider pairs. It refuses to start them without the explicit paid flag:

```sh
python3 scripts/live_check.py \
  --tier paid \
  --allow-paid \
  --paid-providers anthropic,claude-code,codex \
  --codex-model YOUR_CODEX_MODEL \
  --work-root /tmp/meta-benchmark-live-paid
```

The Meta routes in the paid tier also default to `muse-ember-1.0`. The Claude routes keep a representative Claude model because that route is the thing under test.

The Codex pairs need a model from `--codex-model` or `BENCH_CODEX_MODEL`. Both launchers refuse Codex without one so the recorded run always names what was measured. Without a model or a `codex` binary on PATH, the harness records those two pairs as skipped with the reason instead of failing them.

I keep paid approval narrow. Approve the providers in the command for that pass only. Do not turn a general statement about cost into permission for later paid runs.

To test an installed binary instead of a source build, pass its path. This is the right mode after a GitHub release exists:

```sh
python3 scripts/live_check.py \
  --tier smoke \
  --go-bin ~/.local/bin/meta-benchmark \
  --work-root /tmp/meta-benchmark-live-release
```

Unit suites stay separate by default. Add them only when the pass should prove them on that machine as well:

```sh
python3 scripts/live_check.py --tier core --run-unit-suites
```

## What the script decides

The script compares structures, not creative output. For each paired run it checks exit codes, report counts, statuses, task checks, report keys, value types, and null placement. It drops the fields that legitimately vary each run before that shape comparison.

Cross-reads are stricter. The same recorded data goes through both readers. Values must match, apart from elapsed time on a running selection.

The fake browser opener proves command selection only. It does not prove a tab appeared. The result bundle keeps that as a manual item.

## Return trip

Send back five things:

1. The exact commit SHA and binary version.
2. The generated summary table.
3. Every failed check ID with its decisive output.
4. The results directory path on the WSL machine.
5. Anything the operator had to do by hand that the script did not describe.

I copy the verdicts into `docs/live-test-results-template.md`, or an operator can fill a copy during the pass. I do not bury the result in chat alone when it gates a release decision.

## Fix loop

Freeze the candidate while WSL tests it. Do not push fixes into the same test run and call the result one pass.

When a check fails, I reproduce it on the Mac where I can. I add the focused regression test first. I fix the root cause in Go and Python while both still ship. Then WSL reruns the failed tier plus a short smoke pass on the new commit.

## Pass bar

A tier passes when every automated check in it passes on the same commit. Manual items remain open until I observe them or accept them as not run. A skipped guard is not a pass for that guard.

For a release candidate, I also want the published archive installed through `install.sh`, not only a source build. That proves the artifact name, checksum file, binary name, and version injection line up.

