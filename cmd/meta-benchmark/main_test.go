package main

import (
	"io"
	"os"
	"path/filepath"
	"strings"
	"testing"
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
