package main

import (
	"encoding/json"
	"io"
	"os"
	"os/exec"
	"os/signal"
	"path/filepath"
	"strconv"
	"strings"
	"syscall"
	"testing"
	"time"
)

func TestVersionString(t *testing.T) {
	if versionString() != "meta-benchmark dev" {
		t.Errorf("version = %q, want the dev build label", versionString())
	}
}

func TestParseArgsForms(t *testing.T) {
	args, msg, code := parseArgs([]string{"--provider", "echo", "hi", "there", "--minimal", "--timeout", "30"})
	if code != -1 || msg != "" {
		t.Fatalf("parse = %q %d", msg, code)
	}
	if args.provider != "echo" || !args.minimal || args.timeout == nil || *args.timeout != 30 {
		t.Errorf("args = %+v", args)
	}
	if strings.Join(args.promptWords, " ") != "hi there" {
		t.Errorf("prompt = %v", args.promptWords)
	}
	args, _, _ = parseArgs([]string{"--model=m2", "hi"})
	if args.model != "m2" || !args.hasModel {
		t.Errorf("equals form = %+v", args)
	}
}

func TestParseArgsErrors(t *testing.T) {
	for _, argv := range [][]string{
		{"--provider"},
		{"--compare"},
		{"--compare", "bogus", "hi"},
		{"--timeout", "soon"},
		{"--nope"},
	} {
		if _, msg, code := parseArgs(argv); code != 2 || msg == "" {
			t.Errorf("%v: got code %d msg %q", argv, code, msg)
		}
	}
	if _, msg, code := parseArgs([]string{"--compare"}); !strings.Contains(msg, "expected one argument") {
		t.Errorf("compare missing = %q code %d", msg, code)
	}
	if _, msg, code := parseArgs([]string{"--compare", "bogus", "hi"}); !strings.Contains(msg, "invalid choice") {
		t.Errorf("compare bogus = %q code %d", msg, code)
	}
	if _, msg, code := parseArgs([]string{"--help"}); code != 0 || !strings.Contains(msg, "usage:") {
		t.Errorf("help = %q code %d", msg, code)
	} else {
		for _, want := range []string{"--compare", "--repeat", "--race", "--watch", "--retro", "--suite|--manifest", "--dry-run", "--resume", "--fresh", "--version", "meta-benchmark serve"} {
			if !strings.Contains(msg, want) {
				t.Errorf("help missing %q:\n%s", want, msg)
			}
		}
		if strings.Contains(msg, "Unported modes") {
			t.Errorf("help still claims modes are unported:\n%s", msg)
		}
	}
}

func TestParseArgsRejectsTimeoutUnderOne(t *testing.T) {
	for _, argv := range [][]string{{"--timeout", "0", "hi"}, {"--timeout=-5", "hi"}} {
		if _, msg, code := parseArgs(argv); code != 2 || !strings.Contains(msg, "at least 1") {
			t.Errorf("%v: code %d msg %q", argv, code, msg)
		}
	}
}

// isolateRun moves run() into an empty temp folder with no
// inherited benchmark settings, so a test's synthetic .env is
// the only one it can see. The UI stays off throughout.
func isolateRun(t *testing.T) string {
	t.Helper()
	dir := t.TempDir()
	t.Chdir(dir)
	for _, k := range []string{"MUSE_PROVIDER", "MUSE_MODEL",
		"META_BENCHMARK_HOME", "BENCH_PRICING", "BENCH_CODEX_MODEL",
		"BENCH_CLAUDE_MODEL", "COMPARE_MODELS", "ANTHROPIC_MAX_TOKENS"} {
		old, present := os.LookupEnv(k)
		os.Unsetenv(k)
		t.Cleanup(func() {
			if present {
				os.Setenv(k, old)
			} else {
				os.Unsetenv(k)
			}
		})
	}
	t.Setenv("RUN_MUSE_NO_UI", "1")
	t.Setenv("PORT", "19999")
	// Echo runs still go through muse exec, and CI has no Muse.
	// A fake that prints one terminal event is all they need.
	bin := filepath.Join(dir, "bin")
	if err := os.MkdirAll(bin, 0o755); err != nil {
		t.Fatal(err)
	}
	script := "#!/bin/sh\n" +
		"echo '{\"payload\":{\"kind\":\"run_terminal\",\"text\":\"echo\"}}'\n"
	if err := os.WriteFile(filepath.Join(bin, "muse"), []byte(script), 0o755); err != nil {
		t.Fatal(err)
	}
	t.Setenv("PATH", bin+string(os.PathListSeparator)+os.Getenv("PATH"))
	return dir
}

func writeDotenv(t *testing.T, dir, text string) {
	t.Helper()
	if err := os.WriteFile(filepath.Join(dir, ".env"), []byte(text), 0o600); err != nil {
		t.Fatal(err)
	}
}

func captureRun(t *testing.T, argv []string) (int, string) {
	t.Helper()
	r, w, err := os.Pipe()
	if err != nil {
		t.Fatal(err)
	}
	oldOut, oldErr := os.Stdout, os.Stderr
	os.Stdout, os.Stderr = w, w
	code := run(argv)
	w.Close()
	os.Stdout, os.Stderr = oldOut, oldErr
	out, _ := io.ReadAll(r)
	r.Close()
	return code, string(out)
}

func TestRunLoadsDotenvBeforeProvider(t *testing.T) {
	dir := isolateRun(t)
	// The bad provider proves run() reads the dotenv before
	// resolving the default, since the old order would have used
	// meta and carried on.
	writeDotenv(t, dir, "MUSE_PROVIDER=anthropicc\n")
	if code, out := captureRun(t, []string{"hi"}); code != 2 ||
		!strings.Contains(out, "unknown provider") {
		t.Errorf("dotenv provider must be seen and rejected, code=%d out=%q", code, out)
	}
}

func TestRunDotenvEchoRecordsOffline(t *testing.T) {
	dir := isolateRun(t)
	writeDotenv(t, dir, "MUSE_PROVIDER=echo\n")
	if code, out := captureRun(t, []string{"hello"}); code != 0 {
		t.Fatalf("echo from dotenv: code=%d out=%q", code, out)
	}
	index, err := os.ReadFile(filepath.Join(dir, "muse-runs", "index.jsonl"))
	if err != nil || !strings.Contains(string(index), `"provider":"echo"`) && !strings.Contains(string(index), `"provider": "echo"`) {
		t.Errorf("index = %q %v", index, err)
	}
}

func TestRunFlagAndEnvironmentBeatDotenv(t *testing.T) {
	dir := isolateRun(t)
	writeDotenv(t, dir, "MUSE_PROVIDER=anthropicc\n")
	if code, out := captureRun(t, []string{"--provider", "echo", "hi"}); code != 0 {
		t.Errorf("flag over dotenv: code=%d out=%q", code, out)
	}
	dir = isolateRun(t)
	writeDotenv(t, dir, "MUSE_PROVIDER=anthropicc\n")
	t.Setenv("MUSE_PROVIDER", "echo")
	if code, out := captureRun(t, []string{"hi"}); code != 0 {
		t.Errorf("environment over dotenv: code=%d out=%q", code, out)
	}
}

func TestRunDotenvBesideDataDirAndBadPricing(t *testing.T) {
	isolateRun(t)
	home := t.TempDir()
	t.Setenv("META_BENCHMARK_HOME", home)
	writeDotenv(t, home, "MUSE_PROVIDER=echo\n")
	if code, out := captureRun(t, []string{"hi"}); code != 0 {
		t.Fatalf("dotenv beside data dir: code=%d out=%q", code, out)
	}
	if _, err := os.Stat(filepath.Join(home, "muse-runs", "index.jsonl")); err != nil {
		t.Errorf("run should land in the data dir home: %v", err)
	}

	dir := isolateRun(t)
	writeDotenv(t, dir, "MUSE_PROVIDER=echo\nBENCH_PRICING=not-json\n")
	if code, out := captureRun(t, []string{"hi"}); code != 2 ||
		!strings.Contains(out, "BENCH_PRICING") {
		t.Errorf("bad dotenv pricing: code=%d out=%q", code, out)
	}
	if _, err := os.Stat(filepath.Join(dir, "muse-runs", "index.jsonl")); !os.IsNotExist(err) {
		t.Error("bad pricing must fail before any run is recorded")
	}
}

func TestRunRejectsFlagCombinations(t *testing.T) {
	isolateRun(t)
	for _, argv := range [][]string{
		{"--race", "hi"}, {"--repeat", "2", "hi"},
		{"--suite", "hi", "extra"}, {"--dry-run", "hi"},
		{"--suite", "--fresh"}, {"--watch", "--compare", "meta"},
		{"--retro", "--watch"}, {"--compare", "meta", "--repeat", "0", "hi"},
	} {
		if code, _ := captureRun(t, argv); code != 2 {
			t.Errorf("%v: code=%d, want 2", argv, code)
		}
	}
}

func TestRunDefaultSuiteFromEmptyFolder(t *testing.T) {
	dir := isolateRun(t)
	writeDotenv(t, dir, "MUSE_PROVIDER=echo\n")
	code, out := captureRun(t, []string{"--suite", "--dry-run"})
	if code != 0 || !strings.Contains(out, "sky-one-shot") {
		t.Fatalf("embedded suite: code=%d out=%q", code, out)
	}
	// A named file must still exist, even under the default name.
	if code, _ := captureRun(t, []string{"--suite", "golden-prompts.json", "--dry-run"}); code != 2 {
		t.Errorf("named missing suite: code=%d, want 2", code)
	}
	// A local file wins over the embedded copy.
	local := `{"prompts":[{"name":"local-only","prompt":"hi","provider":"echo"}]}`
	if err := os.WriteFile(filepath.Join(dir, "golden-prompts.json"), []byte(local), 0o644); err != nil {
		t.Fatal(err)
	}
	code, out = captureRun(t, []string{"--suite", "--dry-run"})
	if code != 0 || !strings.Contains(out, "local-only") || strings.Contains(out, "sky-one-shot") {
		t.Errorf("local suite should win: code=%d out=%q", code, out)
	}
	// Present but broken wins too, so the error names that file
	// instead of quietly running the embedded prompts.
	if err := os.WriteFile(filepath.Join(dir, "golden-prompts.json"), []byte("nope"), 0o644); err != nil {
		t.Fatal(err)
	}
	if code, out := captureRun(t, []string{"--suite", "--dry-run"}); code != 2 ||
		!strings.Contains(out, "not valid JSON") {
		t.Errorf("broken local suite: code=%d out=%q", code, out)
	}
}

func TestStopSignalsCatchesTermAndHup(t *testing.T) {
	set := map[os.Signal]bool{}
	for _, s := range stopSignals() {
		set[s] = true
	}
	for _, want := range []os.Signal{os.Interrupt, syscall.SIGTERM, syscall.SIGHUP} {
		if !set[want] {
			t.Errorf("stopSignals missing %v: %v", want, stopSignals())
		}
	}
}

func TestStopSignalsSkipsIgnoredHup(t *testing.T) {
	ignored := func(s os.Signal) bool { return s == syscall.SIGHUP }
	for _, s := range stopSignalsWith(ignored) {
		if s == syscall.SIGHUP {
			t.Fatal("an ignored SIGHUP must be left alone, so nohup still works")
		}
	}
	if got := stopSignalsWith(func(os.Signal) bool { return false }); len(got) != 3 {
		t.Fatalf("nothing ignored must catch three signals, got %v", got)
	}
}

func TestExitForSignalFollowsShellConvention(t *testing.T) {
	for sig, want := range map[os.Signal]int{
		os.Interrupt: 130, syscall.SIGTERM: 143, syscall.SIGHUP: 129,
	} {
		if got := exitForSignal(sig); got != want {
			t.Errorf("exitForSignal(%v) = %d, want %d", sig, got, want)
		}
	}
}

func TestRunContextRecordsSignal(t *testing.T) {
	sigCh := make(chan os.Signal, 2)
	ctx, cancel, stop := runContext(sigCh)
	defer cancel()
	sigCh <- syscall.SIGTERM
	<-ctx.Done()
	if !stop.sawNonInterrupt() || stop.exitCode() != 143 {
		t.Errorf("stop = signal %v code %d", stop.signal(), stop.exitCode())
	}
	_, cancelLater, quiet := runContext(make(chan os.Signal, 2))
	defer cancelLater()
	if quiet.exitCode() != 130 || quiet.sawNonInterrupt() {
		t.Errorf("no signal must stay 130 without a non-interrupt: %d", quiet.exitCode())
	}
}

// TestLauncherSignalHelper re-runs the test binary as a
// launcher with a fake muse agent, the way TestLeftoverHelper
// does. The parent test below drives it per signal.
func TestLauncherSignalHelper(t *testing.T) {
	if os.Getenv("TEST_LAUNCHER_SIGNAL") == "" {
		return
	}
	if os.Getenv("TEST_LAUNCHER_IGNORE_HUP") != "" {
		signal.Ignore(syscall.SIGHUP)
	}
	if os.Getenv("TEST_LAUNCHER_SIGPIPE") != "" {
		os.Exit(run([]string{"--provider", "meta", "hi"}))
	}
	if os.Getenv("TEST_LAUNCHER_PROMPT") != "" {
		os.Exit(run([]string{"--provider", "echo"}))
	}
	os.Exit(run([]string{"--provider", "echo", "hi"}))
}

func TestLauncherSignalsStopAgent(t *testing.T) {
	signals := []struct {
		name string
		sig  os.Signal
		code int
	}{
		{"SIGINT", os.Interrupt, 130},
		{"SIGTERM", syscall.SIGTERM, 143},
		{"SIGHUP", syscall.SIGHUP, 129},
	}
	for _, c := range signals {
		t.Run(c.name, func(t *testing.T) {
			checkLauncherSignal(t, c.sig, c.code, false)
		})
	}
	t.Run("IgnoredHUP", func(t *testing.T) {
		// nohup style: an already ignored SIGHUP is left
		// alone, so the run survives it and a later SIGTERM
		// still stops the agent with 143.
		checkLauncherSignal(t, syscall.SIGTERM, 143, true)
	})
}

func checkLauncherSignal(t *testing.T, sig os.Signal, wantCode int, ignoreHUP bool) {
	t.Helper()
	dir := t.TempDir()
	home := filepath.Join(dir, "home")
	bin := filepath.Join(dir, "bin")
	if err := os.MkdirAll(bin, 0o755); err != nil {
		t.Fatal(err)
	}
	pidFile := filepath.Join(dir, "agent.pid")
	script := "#!/bin/sh\necho $$ > \"$MUSE_PID_FILE\"\nsleep 30\n"
	if err := os.WriteFile(filepath.Join(bin, "muse"), []byte(script), 0o755); err != nil {
		t.Fatal(err)
	}
	cmd := exec.Command(os.Args[0], "-test.run=^TestLauncherSignalHelper$")
	cmd.Dir = dir
	cmd.Env = append(os.Environ(),
		"TEST_LAUNCHER_SIGNAL=1",
		"PATH="+bin+":"+os.Getenv("PATH"),
		"MUSE_PID_FILE="+pidFile,
		"META_BENCHMARK_HOME="+home,
		"MUSE_SESSIONS_DIR="+filepath.Join(dir, "sessions"),
		"RUN_MUSE_NO_UI=1",
		"PORT=19991",
	)
	if ignoreHUP {
		cmd.Env = append(cmd.Env, "TEST_LAUNCHER_IGNORE_HUP=1")
	}
	var stdout, stderr strings.Builder
	cmd.Stdout, cmd.Stderr = &stdout, &stderr
	if err := cmd.Start(); err != nil {
		t.Fatal(err)
	}
	agentPID := waitForAgent(t, pidFile)
	if ignoreHUP {
		if err := cmd.Process.Signal(syscall.SIGHUP); err != nil {
			t.Fatal(err)
		}
		time.Sleep(time.Second)
		if err := cmd.Process.Signal(syscall.Signal(0)); err != nil {
			t.Fatalf("launcher died from an ignored SIGHUP: %v\n%s", err, stderr.String())
		}
		if err := syscall.Kill(agentPID, 0); err != nil {
			t.Fatalf("agent died from an ignored SIGHUP: %v", err)
		}
	}
	if err := cmd.Process.Signal(sig); err != nil {
		t.Fatal(err)
	}
	err := cmd.Wait()
	code := 0
	if exitErr, ok := err.(*exec.ExitError); ok {
		code = exitErr.ExitCode()
	} else if err != nil {
		t.Fatalf("wait = %v\n%s", err, stderr.String())
	}
	if code != wantCode {
		t.Errorf("exit = %d, want %d\nstdout: %s\nstderr: %s", code, wantCode, &stdout, &stderr)
	}
	deadline := time.Now().Add(10 * time.Second)
	for {
		if err := syscall.Kill(agentPID, 0); err != nil {
			break
		}
		if time.Now().After(deadline) {
			t.Fatalf("agent %d still alive after %v", agentPID, sig)
		}
		time.Sleep(20 * time.Millisecond)
	}
	data, err := os.ReadFile(filepath.Join(home, "muse-runs", "index.jsonl"))
	if err != nil {
		t.Fatalf("index = %v\n%s", err, stderr.String())
	}
	lines := strings.Split(strings.TrimSpace(string(data)), "\n")
	var last map[string]any
	if err := json.Unmarshal([]byte(lines[len(lines)-1]), &last); err != nil {
		t.Fatal(err)
	}
	if last["status"] != "interrupted" {
		t.Errorf("last index row status = %v, want interrupted: %v", last["status"], last)
	}
}

func launcherFixture(t *testing.T, script string, env ...string) (*exec.Cmd, string, string) {
	t.Helper()
	dir := t.TempDir()
	home := filepath.Join(dir, "home")
	bin := filepath.Join(dir, "bin")
	if err := os.MkdirAll(bin, 0o755); err != nil {
		t.Fatal(err)
	}
	pidFile := filepath.Join(dir, "agent.pid")
	if err := os.WriteFile(filepath.Join(bin, "muse"), []byte(script), 0o755); err != nil {
		t.Fatal(err)
	}
	cmd := exec.Command(os.Args[0], "-test.run=^TestLauncherSignalHelper$")
	cmd.Dir = dir
	cmd.Env = append(os.Environ(),
		"TEST_LAUNCHER_SIGNAL=1",
		"PATH="+bin+":"+os.Getenv("PATH"),
		"MUSE_PID_FILE="+pidFile,
		"META_BENCHMARK_HOME="+home,
		"MUSE_SESSIONS_DIR="+filepath.Join(dir, "sessions"),
		"RUN_MUSE_NO_UI=1",
		"PORT=19991",
	)
	cmd.Env = append(cmd.Env, env...)
	return cmd, home, pidFile
}

func waitLauncher(t *testing.T, cmd *exec.Cmd, timeout time.Duration) (int, bool) {
	t.Helper()
	done := make(chan error, 1)
	go func() { done <- cmd.Wait() }()
	select {
	case err := <-done:
		if exitErr, ok := err.(*exec.ExitError); ok {
			return exitErr.ExitCode(), true
		}
		if err != nil {
			t.Fatalf("wait = %v", err)
		}
		return 0, true
	case <-time.After(timeout):
		_ = cmd.Process.Kill()
		<-done
		return 0, false
	}
}

func lastIndexRow(t *testing.T, home string) map[string]any {
	t.Helper()
	data, err := os.ReadFile(filepath.Join(home, "muse-runs", "index.jsonl"))
	if err != nil {
		t.Fatalf("index = %v", err)
	}
	lines := strings.Split(strings.TrimSpace(string(data)), "\n")
	var last map[string]any
	if err := json.Unmarshal([]byte(lines[len(lines)-1]), &last); err != nil {
		t.Fatal(err)
	}
	return last
}

// A stdout reader going away mid-run must not kill the launcher
// and orphan the agent. The fake lands calls in its session log
// so the live watch keeps printing while it runs.
func TestLauncherSurvivesBrokenStdoutPipe(t *testing.T) {
	record := `{"recorded_at":1792791769858843,"payload_type":"runtime.session","payload":{"kind":"run","event":{"kind":"model_completed","duration_ms":10,"usage":{"input_tokens":10,"output_tokens":1,"cached_tokens":0,"reasoning_tokens":0}}}}`
	script := "#!/bin/sh\n" +
		"if [ \"$1\" != \"exec\" ]; then echo \"muse 0.0.0-test\"; exit 0; fi\n" +
		"echo $$ > \"$MUSE_PID_FILE\"\n" +
		"sid=\"\"\n" +
		"while [ $# -gt 0 ]; do case \"$1\" in --session-id) shift; sid=\"$1\";; esac; shift; done\n" +
		"mkdir -p \"$MUSE_SESSIONS_DIR/$sid\"\n" +
		"i=0\n" +
		"while [ $i -lt 40 ]; do echo '" + record + "' >> \"$MUSE_SESSIONS_DIR/$sid/session.jsonl\"; i=$((i+1)); sleep 0.1; done\n" +
		"sleep 2\n"
	cmd, home, pidFile := launcherFixture(t, script, "TEST_LAUNCHER_SIGPIPE=1")
	readEnd, writeEnd, err := os.Pipe()
	if err != nil {
		t.Fatal(err)
	}
	defer readEnd.Close()
	cmd.Stdout = writeEnd
	var stderr strings.Builder
	cmd.Stderr = &stderr
	drained := make(chan struct{})
	go func() {
		_, _ = io.Copy(io.Discard, readEnd)
		close(drained)
	}()
	if err := cmd.Start(); err != nil {
		t.Fatal(err)
	}
	_ = writeEnd.Close()
	agentPID := waitForAgent(t, pidFile)
	time.Sleep(time.Second)
	_ = readEnd.Close()
	<-drained
	code, exited := waitLauncher(t, cmd, 15*time.Second)
	if !exited {
		t.Fatalf("launcher did not finish after stdout closed\nstderr: %s", &stderr)
	}
	if code != 0 {
		t.Fatalf("exit = %d, want 0 (a SIGPIPE kill shows as -1)\nstderr: %s", code, &stderr)
	}
	if err := syscall.Kill(agentPID, 0); err == nil {
		_ = syscall.Kill(agentPID, syscall.SIGKILL)
		t.Fatalf("agent %d still alive after the launcher finished", agentPID)
	}
	last := lastIndexRow(t, home)
	if last["status"] == "running" || last["status"] == nil {
		t.Errorf("last index row = %v, want a final status", last)
	}
}

// A run error prints, but a SIGTERM that stopped the run still
// ends the prompt loop with 143.
func TestPromptLoopExitsOnTermAfterRunError(t *testing.T) {
	script := "#!/bin/sh\n" +
		"echo $$ > \"$MUSE_PID_FILE\"\n" +
		"idx=\"$META_BENCHMARK_HOME/muse-runs/index.jsonl\"\n" +
		"rm \"$idx\"; mkdir \"$idx\"\n" +
		"sleep 30\n"
	cmd, _, pidFile := launcherFixture(t, script, "TEST_LAUNCHER_PROMPT=1")
	stdin, err := cmd.StdinPipe()
	if err != nil {
		t.Fatal(err)
	}
	var stdout, stderr strings.Builder
	cmd.Stdout, cmd.Stderr = &stdout, &stderr
	if err := cmd.Start(); err != nil {
		t.Fatal(err)
	}
	defer stdin.Close()
	if _, err := io.WriteString(stdin, "hi\n"); err != nil {
		t.Fatal(err)
	}
	agentPID := waitForAgent(t, pidFile)
	if err := cmd.Process.Signal(syscall.SIGTERM); err != nil {
		t.Fatal(err)
	}
	code, exited := waitLauncher(t, cmd, 15*time.Second)
	if !exited {
		_ = syscall.Kill(agentPID, syscall.SIGKILL)
		t.Fatalf("launcher waited at the prompt after SIGTERM\nstdout: %s\nstderr: %s", &stdout, &stderr)
	}
	if code != 143 {
		t.Errorf("exit = %d, want 143\nstdout: %s\nstderr: %s", code, &stdout, &stderr)
	}
}

func waitForAgent(t *testing.T, pidFile string) int {
	t.Helper()
	deadline := time.Now().Add(10 * time.Second)
	for {
		data, err := os.ReadFile(pidFile)
		if err == nil {
			if pid, err := strconv.Atoi(strings.TrimSpace(string(data))); err == nil {
				return pid
			}
		}
		if time.Now().After(deadline) {
			t.Fatalf("agent never started: %v", err)
		}
		time.Sleep(10 * time.Millisecond)
	}
}
