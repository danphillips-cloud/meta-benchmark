package runner

import (
	"bytes"
	"context"
	"io"
	"math"
	"os"
	"os/exec"
	"path/filepath"
	"sync"
	"syscall"
	"time"
)

// Verdict asks to stop the process at once because an
// approval prompt appeared. Tool may be nil when the approval
// record carried no tool name, .
type Verdict struct {
	Tool *string
}

// WatchFunc is polled while a process runs. A non-nil verdict
// stops the process the same way a timeout does.
type WatchFunc func() *Verdict

// StampedLine is one stdout line with its arrival stamp in ms.
type StampedLine struct {
	ArrivalMS int64
	Line      string
}

// ProcResult is the exit state of one harness process.
type ProcResult struct {
	WallMS      int64
	ExitCode    int
	TimedOut    bool
	Interrupted bool
	Lines       []StampedLine
	// ApprovalStop records that a watch verdict stopped the run.
	// NeedsApproval may still be nil when the approval record
	// carried no tool name.
	ApprovalStop  bool
	NeedsApproval *string
}

// lineSink collects stamped lines for watchers that follow
// arrivals as they land.
type lineSink struct {
	mu    sync.Mutex
	lines []StampedLine
}

func (s *lineSink) append(line StampedLine) {
	s.mu.Lock()
	s.lines = append(s.lines, line)
	s.mu.Unlock()
}

func (s *lineSink) snapshot() []StampedLine { return s.since(0) }

// since returns the lines from index on. A watcher polling
// every 250 ms shouldn't copy the whole stream to read the
// few lines that landed since its last look.
func (s *lineSink) since(index int) []StampedLine {
	s.mu.Lock()
	defer s.mu.Unlock()
	if index > len(s.lines) {
		index = len(s.lines)
	}
	return append([]StampedLine(nil), s.lines[index:]...)
}

// lineWriter is the child stdout target. Writing through a
// writer instead of reading a manual pipe matters: Cmd.Wait
// closes a StdoutPipe on exit and can drop buffered output,
// including a final result line. With a writer, Wait drains
// every byte before it returns.
type lineWriter struct {
	mu      sync.Mutex
	sink    *lineSink
	file    *os.File
	started time.Time
	buf     []byte
}

func (w *lineWriter) Write(p []byte) (int, error) {
	w.mu.Lock()
	defer w.mu.Unlock()
	if _, err := w.file.Write(p); err != nil {
		return 0, err
	}
	// No fsync per write. The live page reads through the OS
	// cache, and a power cut mid-run isn't worth a disk round
	// trip for every streamed line.
	w.buf = append(w.buf, p...)
	for {
		i := bytes.IndexByte(w.buf, '\n')
		if i < 0 {
			break
		}
		line := string(w.buf[:i+1])
		w.buf = w.buf[i+1:]
		w.sink.append(StampedLine{
			ArrivalMS: roundMS(time.Since(w.started)), Line: line})
	}
	return len(p), nil
}

func (w *lineWriter) flushRemainder() {
	w.mu.Lock()
	defer w.mu.Unlock()
	if len(w.buf) > 0 {
		w.sink.append(StampedLine{
			ArrivalMS: roundMS(time.Since(w.started)), Line: string(w.buf)})
		w.buf = nil
	}
}

func roundMS(d time.Duration) int64 {
	return int64(math.RoundToEven(float64(d) / float64(time.Millisecond)))
}

// RunProcess runs one harness process in its own process
// group, writing stdout to stdoutPath and stderr beside it.
// The context carries target-independent stops (race legs and
// Ctrl+C). Timeout and stops send SIGTERM to the group, then
// SIGKILL after 10 seconds, .
func RunProcess(ctx context.Context, argv []string, cwd string, env []string,
	stdoutPath string, timeoutSeconds int, inputText *string,
	watch WatchFunc, sink *lineSink) (ProcResult, error) {
	started := time.Now()
	if sink == nil {
		sink = &lineSink{}
	}
	outFile, err := os.Create(stdoutPath)
	if err != nil {
		return ProcResult{}, err
	}
	defer outFile.Close()
	errFile, err := os.Create(filepath.Join(filepath.Dir(stdoutPath), "stderr.log"))
	if err != nil {
		return ProcResult{}, err
	}
	defer errFile.Close()

	cmd := exec.Command(argv[0], argv[1:]...)
	cmd.Dir = cwd
	cmd.Env = env
	cmd.SysProcAttr = &syscall.SysProcAttr{Setpgid: true}
	// A detached descendant holding stdout must not defeat the
	// timeout. The leader's exit is the end, with a short grace
	// for its output to drain.
	cmd.WaitDelay = time.Second
	cmd.Stderr = errFile
	writer := &lineWriter{sink: sink, file: outFile, started: started}
	cmd.Stdout = writer
	var stdin io.WriteCloser
	if inputText != nil {
		stdin, err = cmd.StdinPipe()
		if err != nil {
			return ProcResult{}, err
		}
	}
	if err := cmd.Start(); err != nil {
		return ProcResult{}, err
	}

	if inputText != nil {
		go func() {
			_, _ = io.WriteString(stdin, *inputText)
			_ = stdin.Close()
		}()
	}

	done := make(chan error, 1)
	go func() { done <- cmd.Wait() }()

	// reapGroup leaves nothing in the leader's group writing
	// files or holding the pipe once the leader exits. A clean
	// exit gets SIGTERM first. The stop path already sent it.
	reapGroup := func() {
		if syscall.Kill(-cmd.Process.Pid, syscall.SIGTERM) != nil {
			return
		}
		deadline := time.Now().Add(time.Second)
		for time.Now().Before(deadline) {
			if syscall.Kill(-cmd.Process.Pid, 0) != nil {
				return
			}
			time.Sleep(20 * time.Millisecond)
		}
		_ = syscall.Kill(-cmd.Process.Pid, syscall.SIGKILL)
	}
	stop := func() int {
		_ = syscall.Kill(-cmd.Process.Pid, syscall.SIGTERM)
		var waitErr error
		select {
		case waitErr = <-done:
		case <-time.After(10 * time.Second):
			_ = syscall.Kill(-cmd.Process.Pid, syscall.SIGKILL)
			waitErr = <-done
		}
		reapGroup()
		return exitCodeOf(cmd, waitErr)
	}

	result := ProcResult{}
	var deadline time.Time
	if timeoutSeconds > 0 {
		deadline = started.Add(time.Duration(timeoutSeconds) * time.Second)
	}
	exitCode := 0
loop:
	for {
		select {
		case waitErr := <-done:
			exitCode = exitCodeOf(cmd, waitErr)
			break loop
		case <-time.After(250 * time.Millisecond):
		}
		if watch != nil {
			if verdict := watch(); verdict != nil {
				result.ApprovalStop = true
				result.NeedsApproval = verdict.Tool
				exitCode = stop()
				break loop
			}
		}
		select {
		case <-ctx.Done():
			result.Interrupted = true
			exitCode = stop()
			break loop
		default:
		}
		if !deadline.IsZero() && !time.Now().Before(deadline) {
			result.TimedOut = true
			exitCode = stop()
			break loop
		}
	}
	result.WallMS = roundMS(time.Since(started))
	reapGroup()
	result.ExitCode = exitCode
	writer.flushRemainder()
	result.Lines = sink.snapshot()
	return result, nil
}

func exitCodeOf(cmd *exec.Cmd, waitErr error) int {
	if cmd.ProcessState != nil {
		return cmd.ProcessState.ExitCode()
	}
	if waitErr != nil {
		return 1
	}
	return 0
}
