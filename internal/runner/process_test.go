package runner

import (
	"context"
	"errors"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"
)

func TestRunProcessCapturesLinesAndStderr(t *testing.T) {
	dir := t.TempDir()
	outPath := filepath.Join(dir, "events.jsonl")
	result, err := RunProcess(context.Background(),
		[]string{"sh", "-c", "printf 'a\nb\n'; echo oops >&2"},
		dir, os.Environ(), outPath, 10, nil, nil, nil)
	if err != nil {
		t.Fatal(err)
	}
	if result.ExitCode != 0 || result.TimedOut || result.Interrupted {
		t.Fatalf("result = %+v", result)
	}
	if len(result.Lines) != 2 || result.Lines[0].Line != "a\n" || result.Lines[1].Line != "b\n" {
		t.Fatalf("lines = %+v", result.Lines)
	}
	if result.Lines[1].ArrivalMS < result.Lines[0].ArrivalMS {
		t.Error("arrival stamps must not go backwards")
	}
	out, _ := os.ReadFile(outPath)
	if string(out) != "a\nb\n" {
		t.Errorf("stdout file = %q", out)
	}
	errText, _ := os.ReadFile(filepath.Join(dir, "stderr.log"))
	if !strings.Contains(string(errText), "oops") {
		t.Errorf("stderr file = %q", errText)
	}
	if result.WallMS < 0 {
		t.Errorf("wall = %d", result.WallMS)
	}
}

func TestRunProcessTimeoutKillsGroup(t *testing.T) {
	dir := t.TempDir()
	start := time.Now()
	result, err := RunProcess(context.Background(),
		[]string{"sh", "-c", "sleep 30"}, dir, os.Environ(),
		filepath.Join(dir, "events.jsonl"), 1, nil, nil, nil)
	if err != nil {
		t.Fatal(err)
	}
	elapsed := time.Since(start)
	if !result.TimedOut {
		t.Fatalf("result = %+v", result)
	}
	if elapsed > 8*time.Second {
		t.Errorf("timeout took %v", elapsed)
	}
	if result.ExitCode == 0 {
		t.Errorf("killed process must not report exit 0: %+v", result)
	}
}

func TestRunProcessContextCancelIsInterrupted(t *testing.T) {
	dir := t.TempDir()
	ctx, cancel := context.WithTimeout(context.Background(), 300*time.Millisecond)
	defer cancel()
	result, err := RunProcess(ctx,
		[]string{"sh", "-c", "sleep 30"}, dir, os.Environ(),
		filepath.Join(dir, "events.jsonl"), 60, nil, nil, nil)
	if err != nil {
		t.Fatal(err)
	}
	if !result.Interrupted || result.TimedOut {
		t.Fatalf("result = %+v", result)
	}
}

func TestRunProcessWatchVerdictStops(t *testing.T) {
	dir := t.TempDir()
	tool := "FakeTool"
	polls := 0
	watch := func() *Verdict {
		polls++
		return &Verdict{Tool: &tool}
	}
	result, err := RunProcess(context.Background(),
		[]string{"sh", "-c", "sleep 30"}, dir, os.Environ(),
		filepath.Join(dir, "events.jsonl"), 60, nil, watch, nil)
	if err != nil {
		t.Fatal(err)
	}
	if result.NeedsApproval == nil || *result.NeedsApproval != "FakeTool" {
		t.Fatalf("result = %+v", result)
	}
	if polls == 0 {
		t.Error("watch was never polled")
	}
}

// Wall ends at the agent exit, not when a slow watch next
// returns. Wide margins keep the timing cases off CI flakes.
func TestRunProcessWallStampsExitNotWatchReturn(t *testing.T) {
	dir := t.TempDir()
	watch := func() *Verdict {
		time.Sleep(700 * time.Millisecond)
		return nil
	}
	result, err := RunProcess(context.Background(),
		[]string{"sh", "-c", "sleep 0.3"}, dir, os.Environ(),
		filepath.Join(dir, "events.jsonl"), 10, nil, watch, nil)
	if err != nil {
		t.Fatal(err)
	}
	if result.ExitCode != 0 || result.TimedOut || result.Interrupted {
		t.Fatalf("result = %+v", result)
	}
	if result.WallMS < 150 || result.WallMS > 650 {
		t.Errorf("wall = %d ms, want near the 300 ms agent exit", result.WallMS)
	}
}

func TestRunProcessWallIgnoresBackgroundStdoutHolder(t *testing.T) {
	dir := t.TempDir()
	pidPath := filepath.Join(dir, "pid")
	// A shell leader starts fast in every build mode. A
	// re-exec test binary under race can take over a second
	// to reach its own exit, which is not what this measures.
	script := "sleep 30 & echo $! > \"" + pidPath + "\"; printf 'hi\\n'\n"
	start := time.Now()
	result, err := RunProcess(context.Background(),
		[]string{"sh", "-c", script},
		dir, os.Environ(),
		filepath.Join(dir, "events.jsonl"), 10, nil, nil, nil)
	elapsed := time.Since(start)
	if err != nil {
		t.Fatal(err)
	}
	if result.ExitCode != 0 || result.TimedOut {
		t.Fatalf("result = %+v", result)
	}
	if result.WallMS > 700 {
		t.Errorf("wall = %d ms, want the leader exit, not the stdout drain", result.WallMS)
	}
	if elapsed.Milliseconds()-result.WallMS < 700 {
		t.Errorf("elapsed %v minus wall %d ms leaves no drain after exit", elapsed, result.WallMS)
	}
	deadPID(t, pidPath)
}

// A run that finishes inside its limit during a slow watch is
// completed, not a timeout noticed too late.
func TestRunProcessFinishedDuringSlowWatchIsNotTimeout(t *testing.T) {
	dir := t.TempDir()
	watch := func() *Verdict {
		time.Sleep(900 * time.Millisecond)
		return nil
	}
	result, err := RunProcess(context.Background(),
		[]string{"sh", "-c", "sleep 0.6"}, dir, os.Environ(),
		filepath.Join(dir, "events.jsonl"), 1, nil, watch, nil)
	if err != nil {
		t.Fatal(err)
	}
	if result.TimedOut || result.Interrupted || result.ExitCode != 0 {
		t.Fatalf("result = %+v, want completed", result)
	}
	if result.WallMS > 950 {
		t.Errorf("wall = %d ms, want near the 600 ms agent exit", result.WallMS)
	}
}

// One deadline rule, wherever the exit is noticed. A finish
// just past the limit is a timeout whether the 250 ms wait
// or the after-watch check sees it first. The two watch
// lengths steer the same 1.05 s exit into each branch.
func TestRunProcessLateFinishIsAlwaysTimeout(t *testing.T) {
	for _, watchMS := range []int{400, 200} {
		t.Run(map[int]string{400: "after_watch", 200: "during_wait"}[watchMS], func(t *testing.T) {
			dir := t.TempDir()
			watch := func() *Verdict {
				time.Sleep(time.Duration(watchMS) * time.Millisecond)
				return nil
			}
			result, err := RunProcess(context.Background(),
				[]string{"sh", "-c", "sleep 1.05"}, dir, os.Environ(),
				filepath.Join(dir, "events.jsonl"), 1, nil, watch, nil)
			if err != nil {
				t.Fatal(err)
			}
			if !result.TimedOut {
				t.Fatalf("watch %d ms = %+v, want timeout for a finish past the limit", watchMS, result)
			}
			if result.WallMS <= 1000 {
				t.Errorf("wall = %d ms, want the late exit past 1000", result.WallMS)
			}
		})
	}
}

func TestRunProcessKeepsLargeBurstAndLastLine(t *testing.T) {
	dir := t.TempDir()
	outPath := filepath.Join(dir, "events.jsonl")
	result, err := RunProcess(context.Background(),
		[]string{"sh", "-c", `awk 'BEGIN{for(i=1;i<=40000;i++) printf "line %d\n", i; printf "last-no-newline"}'`},
		dir, os.Environ(), outPath, 30, nil, nil, nil)
	if err != nil {
		t.Fatal(err)
	}
	if result.ExitCode != 0 {
		t.Fatalf("result = %+v", result)
	}
	if len(result.Lines) != 40001 {
		t.Fatalf("lines = %d, want 40001", len(result.Lines))
	}
	if got := result.Lines[len(result.Lines)-1].Line; got != "last-no-newline" {
		t.Errorf("last line = %q", got)
	}
	out, err := os.ReadFile(outPath)
	if err != nil {
		t.Fatal(err)
	}
	if !strings.HasSuffix(string(out), "last-no-newline") ||
		strings.Count(string(out), "\n") != 40000 {
		t.Errorf("stdout file lost output: %d bytes", len(out))
	}
}

type failingWriter struct{}

func (failingWriter) Write([]byte) (int, error) {
	return 0, errors.New("disk full")
}

// A failed write closes the pipe read end, so the child
// writing into it gets an error and can exit instead of
// blocking on a full pipe nobody drains.
func TestCopyOutputFailingWriterClosesRead(t *testing.T) {
	readEnd, writeEnd, err := os.Pipe()
	if err != nil {
		t.Fatal(err)
	}
	defer writeEnd.Close()
	closed := make(chan struct{})
	copied := make(chan struct{})
	go func() {
		copyOutput(failingWriter{}, readEnd, func() {
			_ = readEnd.Close()
			close(closed)
		})
		close(copied)
	}()
	if _, err := writeEnd.WriteString("one line\n"); err != nil {
		t.Fatal(err)
	}
	select {
	case <-closed:
	case <-time.After(5 * time.Second):
		t.Fatal("copy never closed the read end after a failed write")
	}
	select {
	case <-copied:
	case <-time.After(5 * time.Second):
		t.Fatal("copy never returned after a failed write")
	}
	// The old reader being gone is what unblocks the child.
	// Keep filling the pipe until the close shows up as an
	// error for the writer.
	deadline := time.Now().Add(5 * time.Second)
	for {
		if _, err := writeEnd.WriteString(strings.Repeat("x", 8192)); err != nil {
			break
		}
		if time.Now().After(deadline) {
			t.Fatal("writes never failed after the read end closed")
		}
	}
}

func TestRunProcessMissingBinaryErrors(t *testing.T) {
	dir := t.TempDir()
	_, err := RunProcess(context.Background(),
		[]string{"meta-benchmark-no-such-binary"}, dir, os.Environ(),
		filepath.Join(dir, "events.jsonl"), 5, nil, nil, nil)
	if err == nil {
		t.Fatal("missing binary must error")
	}
}
