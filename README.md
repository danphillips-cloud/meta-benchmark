# meta-benchmark

A local benchmark tool for Muse Code, Meta's coding agent. Give it a prompt and it records where the time went, what the run cost, and how it stacks up, all on a results page that runs on your machine.

I built this for the [Meta AI Developer Hackathon](https://cerebralvalley.ai/e/meta-ai-developer-hackathon).

![The jolly Muse mascot as a finish-line timekeeper, holding a stopwatch and a results clipboard under a meta-benchmark finish gantry as glowing model trails race past server racks](docs/images/jolly-timekeeper.jpg)

- **Time.** Where each run's time went: model, tools, approval wait, and Muse's own overhead.
- **Cost.** In the unit you pay in: how much of your Muse plan's limits a run used, or dollars for API runs.
- **Check the work.** A run can finish cleanly and still produce the wrong answer. Manifests add reply and file checks, so repeatable suites report timing and correctness together.
- **Compare.** Put Meta models side by side, or set Muse against Claude Code and Codex on the same prompt and compare medians across repeats.
- **Replay and X-ray.** Watch a run back on its recorded clock, and see how the context grew call by call.
- **Radar.** A fixed set of prompts tracked across Muse versions, so you see when an update makes things slower.

Run data stays local. Prompts go to the provider you choose, but the records live in a `muse-runs/` folder on your machine, and the page is served on `127.0.0.1` only.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/images/overview-dark.jpg">
  <img src="docs/images/overview-light.jpg" alt="The Overview page for one recorded run, with the reply directly below the prompt, the time split cards, and a ranked explanation of where the time went">
</picture>

[Open full size](docs/images/overview-light.jpg)

## Install and get a first result

You need [Muse Code](https://dev.meta.ai/docs/muse-code.md) installed and signed in. The benchmark itself is one Go binary for macOS and Linux on arm64 and amd64. It needs no Python, Node, or Go toolchain.

```sh
curl -fsSL https://raw.githubusercontent.com/danphillips-cloud/meta-benchmark/main/install.sh | sh
```

The installer verifies the SHA-256 checksum, then copies `meta-benchmark` into `~/.local/bin`. If it warns that the folder isn't on your `PATH`, add the line it prints to your shell config and also run `export PATH="$HOME/.local/bin:$PATH"`, because editing the config alone won't fix the terminal you already have open. Run the tool from a folder of your own, since run data lands in `./muse-runs` unless `META_BENCHMARK_HOME` points somewhere else.

Checksums travel with the release, so on their own they only prove the download arrived intact. Releases from v0.3.3 also carry a build attestation, which ties an archive to this repository's release workflow at a specific commit. Checking one takes the GitHub CLI:

```sh
gh attestation verify meta-benchmark_darwin_arm64.tar.gz -R danphillips-cloud/meta-benchmark
```

```sh
muse login
mkdir my-benchmarks && cd my-benchmarks
meta-benchmark --provider echo "hello"
```

Echo repeats your prompt and calls no model, so that first run costs nothing. It still needs the Muse binary installed, because echo is a provider inside Muse itself. The terminal prints `no model call`, then a `UI:` address. The page should open in your browser. If it doesn't, open that address yourself. It's `http://127.0.0.1:8765/` unless you set `PORT`. One server holds that port for the whole machine, so running the tool from another folder switches the page to that folder's history.

Now run a real prompt.

> **Cost.** On a Muse subscription this spends plan allowance and needs no API key. If your Muse login uses an API key instead, the run bills that key. The same warning applies to every Muse run below, and the tool doesn't ask for confirmation.

```sh
meta-benchmark --minimal --model muse-wonder-1.0 "What is 2+2?"
```

I named the model on purpose. The default is Wonder Full, and [Wonder Full](https://dev.meta.ai/docs/muse-wonder) needs a Power Usage or Maximum Usage plan. Drop `--model muse-wonder-1.0` if your plan includes it.

On the page, Overview shows your prompt first, with the reply directly below it. The time cards follow. Read the answer before you read the numbers, because a fast wrong answer isn't a good result.

## Read the rest in this order

1. The [user guide](docs/user-guide.md) covers the whole tool. Providers and what each one costs, comparisons, checked suites, every page view, where files live, and troubleshooting.
2. The [prompt gallery](docs/getting-started.md) has five one-shot app prompts worth benchmarking, plus a frame for writing your own.
3. The [Codex guide](docs/openai.md) sets up OpenAI's CLI and puts Meta, OpenAI, and Claude on one prompt.
4. The [glossary](docs/glossary.md) defines every dashboard label and shows how each number is calculated.
5. [Contributing](CONTRIBUTING.md) is for changing the code, not using it.

## One real test, start to finish

A one-shot prompt puts everything the agent needs in a single instruction, with no follow-up. This one builds a working stopwatch in the run's own workspace, so nothing in your folder changes apart from `muse-runs/`.

> **Cost.** This is a full agent run. It spends Muse plan allowance, or it bills your key if your Muse login uses one. I named standard Wonder so the command works without Wonder Full access, though the recorded run below used Wonder Full.

```sh
meta-benchmark --minimal --model muse-wonder-1.0 "Build a stopwatch page in a new folder named stopwatch. \
Create exactly index.html, style.css, and app.js. \
Show a large glowing ring that sweeps once per second around a big mm:ss.cc readout. \
Add Start, Stop, Lap and Reset buttons, with Space for start and stop and L for lap. \
List laps newest first, with the fastest lap in green and the slowest in red. \
Use a dark theme with one cyan accent. \
Use no external URLs, fonts, images, libraries, or build step. \
It must work by opening index.html from the filesystem. \
Run node --check app.js if node is available, and fix any failure. \
Final reply under 100 words with the controls and the check result."
```

The prompt is built to be checkable in one pass. It names the goal and the exact files first. The buttons, keys, and lap colours give you behaviour you can test by hand. Hard limits keep it offline, and the self-check makes the agent run `node --check` and report the result.

`--minimal` suppresses reminders and foreign personal context. Repeats still vary, and it doesn't make the request much smaller. Muse's own context still rides along: call 1 of my recorded run carried 35,642 input tokens.

The terminal prints each model call as it finishes, then the reply with one summary line. This example is from Muse Code 1.4.25, recorded on 2026-11-23:

```text
[meta/muse-wonder-full-1.0] wall 43840 ms · model 40103 ms · in 149443 · out 3094 · 4 call(s) · completed
```

That login used an API key, so the line has no plan usage. On a subscription login it also shows how far the run moved your plan limits. Your numbers will differ. The split is the point.

### Read it on the page

Overview opens with the prompt and the run's status chips. The reply sits directly below the prompt, above the cards, so you can judge the answer before the timing. The cards then split wall time into model, tools, approval wait, and Muse's own overhead. A dash means the log recorded no usable measurement. I never estimate a number the log didn't give me.

**Timeline** charts each model call in order, with input tokens as the line, then lists every recorded step.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/images/timeline-dark.jpg">
  <img src="docs/images/timeline-light.jpg" alt="Timeline: a bar per model call for the stopwatch run, input tokens as a line, and the full step list below">
</picture>

[Open full size](docs/images/timeline-light.jpg)

**Replay** plays the run back on its recorded clock. Calls land where they landed.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/images/replay-dark.jpg">
  <img src="docs/images/replay-light.jpg" alt="Replay paused mid-run: model call 3 in flight, 2 of 4 calls landed">
</picture>

[Open full size](docs/images/replay-light.jpg)

**X-ray** shows what Muse sent on each call. Here the prompt was 650 bytes of a 108,467 byte first request.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/images/xray-dark.jpg">
  <img src="docs/images/xray-light.jpg" alt="X-ray: request bytes per call split into system prompt, run context, conversation and tool results, growing over 4 calls">
</picture>

[Open full size](docs/images/xray-light.jpg)

Then check the work itself. The generated folder sits under `muse-runs/<run id>/workspace/stopwatch/`. Open its `index.html`, press Space, then L a few times. The fastest lap should turn green and the slowest red.

![The stopwatch built in the recorded run, with three laps](docs/images/stopwatch.jpg)

Completed means the process ended cleanly. It doesn't mean the stopwatch works, which is why this step has you press the buttons. A manifest can automate part of that checking. See [suites and checks](docs/user-guide.md#run-a-suite-and-check-the-work).

### Run it again before you believe it

One run is an anecdote. Two recorded runs of this exact prompt on `muse-wonder-full-1.0` took 15 calls and 94.0 s (Muse Code 1.4.14), then 4 calls and 43.8 s (Muse Code 1.4.25). The Muse versions differ, so this isn't a clean comparison. It does show how far the same work can swing. Neither number is the answer. The pattern across repeats is.

From the fourth matching run on, Overview measures each new run against your usual for that prompt, provider, model, and context. Four runs of `What is 2+2?` on `muse-wonder-full-1.0` took 7.5, 6.3, 5.9 and 7.8 s. On the fourth, the Wall card read 7.8 s with a usual of 6.3 s.

To put models on the same work, add `--compare meta` to a prompt. The default preset runs four Meta models per round, including Wonder Full, so check your plan first and name fewer legs if you need to. The [user guide](docs/user-guide.md#repeat-and-compare) shows how, and it's careful about which presets bill an API key.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/images/compare-dark.jpg">
  <img src="docs/images/compare-light.jpg" alt="Compare: Muse Wonder and Muse Spark on the same prompt across three rounds, with median wall time, model time, tokens, output speed and plan usage for each">
</picture>

[Open full size](docs/images/compare-light.jpg)

Radar lines that same prompt history up by harness version. Run the fixed prompt suite after a Muse update and the newest version gets its own column, with a wall-time change once both sides have enough measured runs. The binary carries that suite, so `meta-benchmark --suite --dry-run` works in any folder and runs nothing.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/images/radar-dark.jpg">
  <img src="docs/images/radar-light.jpg" alt="Radar: checked suite prompts grouped by model and Muse harness version, with median times per version and the change in wall time">
</picture>

[Open full size](docs/images/radar-light.jpg)

Other agents work too, and their cards look emptier for honest reasons. On an API route the Cost card shows dollars. Claude Code doesn't report tool, approval, or per-call model time, so those cards show dashes instead of guesses.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/images/overview-api-dark.jpg">
  <img src="docs/images/overview-api-light.jpg" alt="Overview for a Claude Code run on Meta's API: the Cost card reads $0.1603 at Meta list, and Tools, Approval wait and Muse show dashes">
</picture>

[Open full size](docs/images/overview-api-light.jpg)

## Windows

On Windows, I run it inside WSL2 with Ubuntu. I install WSL from [Microsoft Learn](https://learn.microsoft.com/en-us/windows/wsl/wsl2-install) and keep my work under the Linux home directory, off `/mnt/c`. Then I install the Linux build of Muse inside WSL from [Meta's Muse docs](https://dev.meta.ai/docs/muse-code.md) and run the same installer. Native Windows isn't supported. WSL2 forwards `127.0.0.1`, so the printed page address opens in a Windows browser.

This tool started as a Python script. I rewrote it in Go, ran both side by side through paired runs and two clean releases, then I removed the Python version once the binary had soaked in normal use. Your existing `muse-runs/` history still works. The record format didn't change. One difference matters if you're coming from the old clone. Python always wrote to the repo root, and the binary works in whatever folder you run it from.

If a results server from v0.2.1 or earlier is still running when you upgrade, you'll have to stop it yourself once. Those versions recorded only a process ID, and the launcher won't signal a process it can't prove it owns. The message gives you the `lsof` command that identifies it.

## Configuration

The binary reads these from the environment, or from a `.env` file in the working folder. Without one there, it also checks beside `muse-runs/` when `META_BENCHMARK_HOME` is set. A variable you've already exported wins over the file. Keys belong in one of those two places, never in a prompt or a commit.

| Variable | Default | What it does |
|---|---|---|
| `MODEL_API_KEY` | unset | Key for `muse-*` models on Meta's API |
| `ANTHROPIC_API_KEY` | unset | Key for Claude models |
| `MUSE_MODEL` | `muse-wonder-full-1.0` | Default model for single runs |
| `MUSE_PROVIDER` | `meta` | Default provider for single runs |
| `COMPARE_META` | `meta:muse-wonder-1.0,meta:muse-wonder-full-1.0,meta:muse-spark-1.3,meta:muse-spark-1.2` | Pairs for `--compare meta` |
| `COMPARE_CLAUDE` | `claude-code:muse-wonder-1.0,claude-code:claude-sonnet-5-5` | Pairs for `--compare claude`. Both legs bill an API key |
| `COMPARE_MODELS` | `meta:muse-wonder-1.0,claude-code:muse-wonder-1.0,claude-code:claude-sonnet-5-5` | Pairs for `--compare custom`. The Claude Code legs bill an API key |
| `BENCH_CODEX_MODEL` | unset | Codex model ID when no explicit model is supplied |
| `BENCH_CLAUDE_MODEL` | `claude-sonnet-5-5` | Default model for `claude-code` and `anthropic` |
| `BENCH_PRICING` | unset | Your rates as JSON, USD per million tokens per model, used to work out run cost |
| `META_BASE_URL` | `https://api.meta.ai` | Meta API endpoint |
| `ANTHROPIC_BASE_URL` | `https://api.anthropic.com` | Anthropic API endpoint |
| `MUSE_SESSIONS_DIR` | `~/.local/share/muse/sessions` | Where Muse writes session logs |
| `ANTHROPIC_MAX_TOKENS` | `8192` | Output cap for `anthropic` runs |
| `PORT` | `8765` | Results page port. If another app holds it, the launcher says so and runs carry on without the page. A value that isn't a whole number in range stops the launcher with a message and exit code 2 |
| `RUN_MUSE_NO_UI` | unset | Any value skips the web page. Use `1` |
| `META_BENCHMARK_HOME` | current directory | Parent directory for `muse-runs/` when the default location isn't right. I point it at my Linux home directory under WSL |
| `META_BENCHMARK_INSTALL_DIR` | `~/.local/bin` | Installer only. Where `install.sh` puts the binary |
| `META_BENCHMARK_STATE_DIR` | your cache folder | Where the launcher keeps its per-port server record. You shouldn't need this outside tests |

## Development

[Contributing](CONTRIBUTING.md) has the house rules and the test commands. The short version is that both suites must pass, and the committed `web/app.js` must match a fresh frontend build.

## Licence

[MIT](LICENSE). Unofficial tool, not affiliated with Meta.
