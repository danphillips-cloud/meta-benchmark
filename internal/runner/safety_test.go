package runner

import (
	"context"
	"fmt"
	"io"
	"math"
	"os"
	"os/exec"
	"os/signal"
	"path/filepath"
	"strconv"
	"strings"
	"sync/atomic"
	"syscall"
	"testing"
	"time"
)

func TestSuiteRejectsUnknownKeysAndBadTypes(t *testing.T) {
	for _, bad := range []string{
		`{"prompts":[{"name":"a","prompt":"x"}],"settings":{"max_cost":1}}`,
		`{"prompts":[{"name":"a","prompt":"x"}],"settings":{"concurency":8}}`,
		`{"prompts":[{"name":"a","prompt":"x","providerr":"echo"}]}`,
		`{"prompts":[{"name":"a","prompt":"x"}],"setting":{"repeat":1}}`,
		`{"prompts":[{"name":"a","prompt":"x","provider":"anthropicc"}]}`,
		`{"prompts":[{"name":"a","prompt":"x","provider":123}]}`,
		`{"prompts":[{"name":"a","prompt":"x","model":456}]}`,
		`{"prompts":[{"name":"a","prompt":"x","model":"  "}]}`,
		`{"prompts":[{"name":"a","prompt":"x","minimal":"false"}]}`,
		`{"prompts":[{"name":"a","prompt":"x","skip":null}]}`,
		`{"prompts":[{"name":"a","prompt":"x"}],"settings":{"max_cost_usd":1e999}}`,
		`{"prompts":[{"name":"a","prompt":"x"}],"settings":{"pricing":{"input_per_mtok":1,"output_per_mtok":2,"cached":3}}}`,
	} {
		if _, err := LoadManifest(writeSuiteFile(t, bad)); err == nil {
			t.Errorf("bad suite must error: %s", bad)
		}
	}
	if _, err := ResolveModel("anthropicc", ""); err == nil {
		t.Error("unknown provider must not fall through to Muse")
	}
	for _, raw := range []any{
		map[string]any{"input_per_mtok": math.NaN(), "output_per_mtok": 1.0},
		map[string]any{"input_per_mtok": 1.0, "output_per_mtok": math.Inf(1)},
		`{"input_per_mtok":NaN,"output_per_mtok":1}`,
		`{"input_per_mtok":Infinity,"output_per_mtok":1}`,
	} {
		if _, err := ParsePricing(raw, "test"); err == nil {
			t.Errorf("non-finite pricing must error: %v", raw)
		}
	}
}

func TestEmptyComparePresetAndBadLegError(t *testing.T) {
	t.Setenv("COMPARE_META", " ,, ")
	if _, err := CompareModelsFor("meta"); err == nil {
		t.Error("empty compare preset must error")
	}
	r, _ := newFakeRunner(t, fakeResult(Result{}))
	if _, err := r.RunCompare(context.Background(), "hi", "meta", false, nil, 1, false); err == nil {
		t.Error("empty compare must not succeed")
	}
	t.Setenv("COMPARE_META", "anthropicc:x")
	if _, err := CompareModelsFor("meta"); err == nil {
		t.Error("unknown compare provider must error")
	}
}

func TestPricedTextMirrorsReportedPrecedence(t *testing.T) {
	own := map[string]Rates{"*": {InputPerMTok: f64p(1), OutputPerMTok: f64p(1)}}
	model := func(m string) *string { return &m }
	cases := []struct {
		entry SuiteEntry
		rates map[string]Rates
		want  string
	}{
		{SuiteEntry{Provider: "claude-code", Model: model("claude-x")}, own, "cost reported by Claude Code"},
		{SuiteEntry{Provider: "anthropic", Model: model("muse-wonder-1.0")}, nil, "priced at Meta list if usage is complete"},
		{SuiteEntry{Provider: "anthropic", Model: model("muse-wonder-1.0")}, own, "priced at your rates"},
		{SuiteEntry{Provider: "claude-code", Model: model("muse-wonder-1.0")}, nil, "priced at Meta list if usage is complete"},
	}
	for _, c := range cases {
		if got := pricedText(c.entry, c.rates); got != c.want {
			t.Errorf("%s/%s = %q, want %q", c.entry.Provider, *c.entry.Model, got, c.want)
		}
	}
}

func TestBudgetedRunWithNoCountedCostWarns(t *testing.T) {
	// A muse-* reported figure stays hidden, so the budget counts
	// nothing for a run that plainly cost money.
	path := writeSuiteFile(t, `{"prompts":[{"name":"a","prompt":"x","provider":"claude-code","model":"muse-wonder-1.0"}],
		"settings":{"repeat":1,"max_cost_usd":1}}`)
	r, out := suiteRunner(t, nil)
	r.ClaudeExec = func(ctx context.Context, prompt, runDir, model string, timeoutSeconds int, legLabel string, w io.Writer) Result {
		result := fakeResult(Result{})
		result.Calls = nil // incomplete usage, so list pricing gives nothing
		cost := 5.0
		result.CostUSD = &cost
		return result
	}
	if _, err := r.RunSuite(context.Background(), path, nil, nil, false, false, false, nil); err != nil {
		t.Fatal(err)
	}
	if !strings.Contains(out.String(), "a#1 finished with no counted cost") {
		t.Errorf("budget warning missing: %q", out.String())
	}
}

func TestSuiteStateWriteErrorStopsSuite(t *testing.T) {
	path := writeSuiteFile(t, `{"prompts":[{"name":"a","prompt":"x","provider":"echo"}],
		"settings":{"repeat":1}}`)
	r, _ := suiteRunner(t, func(ctx context.Context, prompt, runDir, provider, model string,
		minimal bool, timeoutSeconds int, sessionID, legLabel string, w io.Writer) Result {
		_ = os.MkdirAll(SuiteStatePath(path)+".tmp", 0o755)
		return fakeResult(Result{})
	})
	code, err := r.RunSuite(context.Background(), path, nil, nil, false, true, false, nil)
	if err == nil || code != 1 {
		t.Fatalf("lost state write must surface: code=%d err=%v", code, err)
	}
}

func TestConcurrentWorkersStopAfterRecordingError(t *testing.T) {
	var prompts []string
	for _, n := range []string{"a", "b", "c", "d", "e", "f"} {
		prompts = append(prompts, fmt.Sprintf(`{"name":%q,"prompt":%q,"provider":"echo"}`, n, n))
	}
	path := writeSuiteFile(t, `{"prompts":[`+strings.Join(prompts, ",")+
		`],"settings":{"repeat":1,"concurrency":2}}`)
	var calls atomic.Int32
	failed := make(chan struct{}, 1)
	r, _ := suiteRunner(t, func(ctx context.Context, prompt, runDir, provider, model string,
		minimal bool, timeoutSeconds int, sessionID, legLabel string, w io.Writer) Result {
		calls.Add(1)
		if prompt == "a" {
			// Make the final report write fail.
			_ = os.RemoveAll(runDir)
			_ = os.WriteFile(runDir, []byte("x"), 0o644)
			failed <- struct{}{}
		} else {
			<-failed
			failed <- struct{}{}
			time.Sleep(300 * time.Millisecond) // let the error land first
		}
		return fakeResult(Result{})
	})
	code, err := r.RunSuite(context.Background(), path, nil, nil, false, false, false, nil)
	if err == nil || code != 1 {
		t.Fatalf("recording error must surface: code=%d err=%v", code, err)
	}
	if got := calls.Load(); got != 2 {
		t.Errorf("workers kept spending after the error: %d calls, want 2 in flight", got)
	}
}

func TestWatchAndRetroWriteErrorsSurface(t *testing.T) {
	sessionSetup(t, "fake-err", "session-turns.jsonl")
	r := quietRunner(t)
	// Data dir is a plain file, so no run can be recorded.
	blocker := filepath.Join(t.TempDir(), "runs")
	if err := os.WriteFile(blocker, []byte("x"), 0o644); err != nil {
		t.Fatal(err)
	}
	r.DataDir = blocker
	if _, err := r.RunRetro(context.Background()); err == nil {
		t.Error("retro must return its write error")
	}
	if strings.Contains(r.Out.(*strings.Builder).String(), "Retro done") {
		t.Errorf("retro claimed success: %q", r.Out.(*strings.Builder).String())
	}
	if err := r.RunWatch(context.Background(), "fake-err"); err == nil {
		t.Error("watch must return its write error")
	}
}

func deadPID(t *testing.T, path string) {
	t.Helper()
	data, err := os.ReadFile(path)
	if err != nil {
		t.Fatal(err)
	}
	pid, err := strconv.Atoi(strings.TrimSpace(string(data)))
	if err != nil {
		t.Fatal(err)
	}
	for i := 0; i < 50; i++ {
		if syscall.Kill(pid, 0) != nil {
			return
		}
		time.Sleep(20 * time.Millisecond)
	}
	_ = syscall.Kill(pid, syscall.SIGKILL)
	t.Errorf("leftover process %d is still alive", pid)
}

// TestLeftoverHelper isn't a test. The safety tests below re-run
// this binary with LEFTOVER_MODE set, so staging a stubborn
// child process needs no interpreter on PATH.
func TestLeftoverHelper(t *testing.T) {
	mode := os.Getenv("LEFTOVER_MODE")
	if mode == "" {
		return
	}
	if strings.HasPrefix(mode, "child-") {
		if mode == "child-detached" {
			_, _ = syscall.Setsid()
		} else {
			signal.Ignore(syscall.SIGTERM)
		}
		_ = os.WriteFile(os.Getenv("LEFTOVER_PID"),
			[]byte(strconv.Itoa(os.Getpid())), 0o644)
		time.Sleep(30 * time.Second)
		os.Exit(0)
	}
	childMode := "child-stubborn"
	if mode == "detached" {
		childMode = "child-detached"
	}
	cmd := exec.Command(os.Args[0], "-test.run=^TestLeftoverHelper$")
	cmd.Env = append(os.Environ(), "LEFTOVER_MODE="+childMode)
	cmd.Stdout = os.Stdout
	cmd.Stderr = os.Stderr
	if err := cmd.Start(); err != nil {
		os.Exit(1)
	}
	// Wait for the child's pidfile, or a clean leader could exit
	// before the child has even started ignoring signals.
	for i := 0; i < 500; i++ {
		if _, err := os.Stat(os.Getenv("LEFTOVER_PID")); err == nil {
			break
		}
		time.Sleep(10 * time.Millisecond)
	}
	if mode == "clean" {
		fmt.Println("hi")
		os.Exit(0)
	}
	time.Sleep(30 * time.Second)
	os.Exit(0)
}

func leftoverEnv(mode, pidPath string) []string {
	return append(os.Environ(), "LEFTOVER_MODE="+mode, "LEFTOVER_PID="+pidPath)
}

func TestRunProcessKillsLeftoverGroup(t *testing.T) {
	// A TERM-ignoring child holds stdout, whether the leader
	// exits cleanly or the run times out around both of them.
	for name, timeout := range map[string]int{"clean": 10, "timeout": 1} {
		t.Run(name, func(t *testing.T) {
			dir := t.TempDir()
			pidPath := filepath.Join(dir, "pid")
			start := time.Now()
			result, err := RunProcess(context.Background(),
				[]string{os.Args[0], "-test.run=^TestLeftoverHelper$"},
				dir, leftoverEnv(name, pidPath),
				filepath.Join(dir, "events.jsonl"), timeout, nil, nil, nil)
			if err != nil {
				t.Fatal(err)
			}
			if time.Since(start) > 8*time.Second {
				t.Errorf("leftover delayed the run: %v", time.Since(start))
			}
			if name == "timeout" && !result.TimedOut {
				t.Errorf("result = %+v", result)
			}
			deadPID(t, pidPath)
		})
	}
}

func TestRunProcessDetachedDescendantCannotDefeatTimeout(t *testing.T) {
	dir := t.TempDir()
	pidPath := filepath.Join(dir, "pid")
	start := time.Now()
	result, err := RunProcess(context.Background(),
		[]string{os.Args[0], "-test.run=^TestLeftoverHelper$"},
		dir, leftoverEnv("detached", pidPath),
		filepath.Join(dir, "events.jsonl"), 1, nil, nil, nil)
	elapsed := time.Since(start)
	if data, e := os.ReadFile(pidPath); e == nil {
		if pid, e := strconv.Atoi(strings.TrimSpace(string(data))); e == nil {
			_ = syscall.Kill(pid, syscall.SIGKILL) // detached, so the test cleans up
		}
	}
	if err != nil || !result.TimedOut {
		t.Fatalf("result=%+v err=%v", result, err)
	}
	if elapsed > 5*time.Second {
		t.Errorf("the drain grace should bound the wait, took %v", elapsed)
	}
}

func TestVersionProbeAndMaxTokens(t *testing.T) {
	dir := t.TempDir()
	script := "#!/bin/sh\necho \"token=${ANTHROPIC_AUTH_TOKEN:-none} key=${ANTHROPIC_API_KEY:-none}\"\n"
	if err := os.WriteFile(filepath.Join(dir, "muse"), []byte(script), 0o755); err != nil {
		t.Fatal(err)
	}
	t.Setenv("PATH", dir+":"+os.Getenv("PATH"))
	t.Setenv("ANTHROPIC_AUTH_TOKEN", "test-not-a-key")
	t.Setenv("ANTHROPIC_API_KEY", "test-not-a-key")
	t.Setenv("CLAUDE_CODE_OAUTH_TOKEN", "test-not-a-key")
	harnessCache.Delete("meta")
	defer harnessCache.Delete("meta")
	if got := HarnessVersion("meta"); got == nil || *got != "token=none key=none" {
		t.Errorf("version probe saw credentials: %v", got)
	}
	for _, env := range CleanEnv() {
		if strings.HasPrefix(env, "CLAUDE_CODE_OAUTH_TOKEN=") {
			t.Error("oauth token must be stripped")
		}
	}
	// A bad token cap fails before the running row exists.
	r, _ := newFakeRunner(t, fakeResult(Result{}))
	t.Setenv("ANTHROPIC_MAX_TOKENS", "abc")
	if _, err := r.RunPrompt(context.Background(), "hi", Options{Provider: "anthropic", Model: "claude-x"}); err == nil {
		t.Fatal("bad ANTHROPIC_MAX_TOKENS must error")
	}
	if _, err := os.Stat(filepath.Join(r.DataDir, "index.jsonl")); !os.IsNotExist(err) {
		t.Error("no row may be written for a bad token cap")
	}
	zero := 0
	if _, err := r.RunPrompt(context.Background(), "hi", Options{Provider: "echo", Timeout: &zero}); err == nil {
		t.Error("timeout under 1 must error")
	}
}
