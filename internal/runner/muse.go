package runner

import (
	"context"
	"encoding/json"
	"fmt"
	"io"
	"math"
	"os"
	"path/filepath"
	"strings"
	"sync"
	"time"

	"meta-benchmark/internal/muselog"
	"meta-benchmark/internal/pricing"
	"meta-benchmark/internal/report"
)

// Totals holds aggregate token counts from a provider.
type Totals struct {
	Input            *int64
	Cached           *int64
	Output           *int64
	Reasoning        *int64
	CacheCreation    *int64
	HasCacheCreation bool
}

func (t *Totals) pricingTokens() *pricing.Tokens {
	if t == nil {
		return nil
	}
	return &pricing.Tokens{Input: t.Input, Cached: t.Cached, Output: t.Output}
}

// Result holds the report fields one provider run produced,
// from one provider run.
type Result struct {
	SessionID       *string
	WallMS          int64
	ExitCode        int
	TimedOut        bool
	Interrupted     bool
	ApprovalStop    bool
	Reply           string
	Calls           []report.Call
	Timeline        []report.TimelineRow
	Command         *string
	UsageModel      *string
	ErrorOverride   *string
	NeedsApproval   *string
	AllowanceEnd    *pricing.Allowance
	APIMS           *float64
	TTFTMS          *float64
	NumTurns        *int64
	CostUSD         *float64
	Totals          *Totals
	BillingMode     *string
	ReasoningEffort *string
	// records is the parsed Muse session log, carried so the
	// time split doesn't parse it a second time.
	records []muselog.Record
}

func emptyResult(command string) Result {
	var cmdPtr *string
	if command != "" {
		cmd := command
		cmdPtr = &cmd
	}
	return Result{WallMS: 0, ExitCode: 1, Command: cmdPtr, Calls: []report.Call{}}
}

// FormatCallLine renders one landed Muse call for the terminal.
func FormatCallLine(n int, call muselog.Call) string {
	secs := "–"
	if call.DurationMS != nil {
		secs = fmt.Sprintf("%.1f s", *call.DurationMS/1000)
	}
	tok := "– in"
	if call.InputTokens != nil {
		tok = fmt.Sprintf("%dk in", int64(math.RoundToEven(float64(*call.InputTokens)/1000)))
	}
	if call.Retries != 0 && call.StalledMS != nil {
		word := "retries"
		if call.Retries == 1 {
			word = "retry"
		}
		return fmt.Sprintf("call %d · %s (%d s stalled, %d %s) · %s",
			n, secs, int64(math.RoundToEven(float64(*call.StalledMS)/1000)), call.Retries, word, tok)
	}
	return fmt.Sprintf("call %d · %s · %s", n, secs, tok)
}

// FormatLiveLine renders one live state for the terminal.
func FormatLiveLine(state muselog.State) string {
	switch state.State {
	case "retrying connection":
		if state.Attempt != nil && *state.Attempt != "" {
			return "retrying connection (attempt " + *state.Attempt + ")"
		}
		return "retrying connection"
	case "waiting for approval":
		if state.Tool != nil && *state.Tool != "" {
			return "waiting for approval: " + *state.Tool
		}
		return "waiting for approval"
	case "tool running":
		if state.Tool != nil && *state.Tool != "" {
			return "tool running: " + *state.Tool
		}
		return "tool running"
	}
	if state.State == "" {
		return "idle"
	}
	return state.State
}

var printMu sync.Mutex

func isTTY(w io.Writer) bool {
	f, ok := w.(*os.File)
	if !ok {
		return false
	}
	info, err := f.Stat()
	return err == nil && info.Mode()&os.ModeCharDevice != 0
}

type liveSeen struct {
	calls      int
	live       string
	path       string
	version    [3]int64 // inode, size, mtimeNS stand-ins: size+mtime used
	hasVersion bool
	verdict    *Verdict
}

// liveWatch polls a Muse session log, printing finished calls
// and the live state, stopping the run on an approval wait.
func liveWatch(sessionID string, seen *liveSeen, label string, out io.Writer) *Verdict {
	path := seen.path
	if path == "" {
		found, ok := muselog.SessionLogPath(sessionID)
		if !ok {
			return nil
		}
		path = found
		seen.path = path
	}
	info, err := os.Stat(path)
	if err != nil {
		seen.path = ""
		seen.hasVersion = false
		return nil
	}
	version := [3]int64{0, info.Size(), info.ModTime().UnixNano()}
	if seen.hasVersion && seen.version == version {
		return seen.verdict
	}
	prefix := ""
	if label != "" {
		prefix = label + " · "
	}
	records := muselog.ReadRecords(path)
	calls := muselog.CallsFromRecords(records)
	for seen.calls < len(calls) {
		seen.calls++
		printMu.Lock()
		if label == "" && isTTY(out) && seen.live != "" {
			clearLiveLine(out, seen.live)
		}
		fmt.Fprintln(out, prefix+FormatCallLine(seen.calls, calls[seen.calls-1]))
		printMu.Unlock()
	}
	state := muselog.LiveState(records)
	if len(records) > 0 || info.Size() == 0 {
		seen.version = version
		seen.hasVersion = true
	}
	seen.verdict = nil
	if state.State == "waiting for approval" {
		seen.verdict = &Verdict{Tool: state.Tool}
		return seen.verdict
	}
	text := FormatLiveLine(state)
	if text != seen.live {
		printMu.Lock()
		switch {
		case text == "ended":
			if label == "" && isTTY(out) && seen.live != "" {
				clearLiveLine(out, seen.live)
			}
		case label != "" || !isTTY(out):
			fmt.Fprintln(out, prefix+text)
		default:
			fmt.Fprint(out, "\r"+text+"   ")
		}
		printMu.Unlock()
		seen.live = text
	}
	return nil
}

func clearLiveLine(out io.Writer, live string) {
	fmt.Fprint(out, "\r"+strings.Repeat(" ", len([]rune(live))+3)+"\r")
}

// RunMuseExec runs one prompt through Muse and returns
// report fields. provider "echo" echoes with no model call.
func RunMuseExec(ctx context.Context, prompt, runDir, provider, model string,
	minimal bool, timeoutSeconds int, sessionID, legLabel string, out io.Writer) Result {
	if sessionID == "" {
		sessionID = newUUID()
	}
	workspace := filepath.Join(runDir, "workspace")
	_ = os.MkdirAll(workspace, 0o755)
	promptFile := filepath.Join(runDir, "prompt.md")
	_ = os.WriteFile(promptFile, []byte(prompt), 0o644)
	argv := []string{"muse", "exec", "--json", "--provider", provider,
		"--prompt-file", promptFile, "--workspace", workspace,
		"--session-id", sessionID, "--approval-mode", "never"}
	if provider != "echo" {
		argv = append(argv, "--model", model)
	}
	if minimal {
		argv = append(argv, "--disable-reminders", "--no-foreign-personal-context")
	}
	command := strings.Join(argv, " ")
	if guard := guardProviderBinary("muse"); guard != "" {
		result := emptyResult(command)
		result.ErrorOverride = &guard
		result.SessionID = &sessionID
		return result
	}
	seen := &liveSeen{}
	var watch WatchFunc
	if provider != "echo" {
		watch = func() *Verdict { return liveWatch(sessionID, seen, legLabel, out) }
	}
	proc, err := RunProcess(ctx, argv, workspace, CleanEnv(),
		filepath.Join(runDir, "events.jsonl"), timeoutSeconds, nil, watch, nil)
	if err != nil {
		result := emptyResult(command)
		msg := err.Error()
		result.ErrorOverride = &msg
		result.SessionID = &sessionID
		return result
	}
	if isTTY(out) && legLabel == "" && seen.live != "" && seen.live != "ended" {
		clearLiveLine(out, seen.live)
	}
	reply := ""
	var usageModel *string
	var allowanceEnd *pricing.Allowance
	data, _ := os.ReadFile(filepath.Join(runDir, "events.jsonl"))
	for _, line := range strings.Split(string(data), "\n") {
		var event map[string]any
		if json.Unmarshal([]byte(line), &event) != nil {
			continue
		}
		payload, _ := event["payload"].(map[string]any)
		switch payload["kind"] {
		case "run_terminal":
			if text, ok := payload["text"].(string); ok && text != "" {
				reply = text
			}
		case "run_usage":
			if models, ok := payload["models"].([]any); ok && len(models) > 0 {
				if first, ok := models[0].(map[string]any); ok {
					if name, ok := first["model"].(string); ok && name != "" {
						usageModel = &name
					}
				}
			}
			if snapshot := pricing.Snapshot(payload["allowance"]); snapshot != nil {
				allowanceEnd = snapshot
			}
		}
	}
	// Parse the session log once. Calls, the timeline, and the
	// time split all read it, and a long session runs to
	// megabytes, so parsing it per consumer was real work at the
	// end of every run.
	var records []muselog.Record
	read := func() []muselog.Call {
		path := seen.path
		if path == "" {
			path, _ = muselog.SessionLogPath(sessionID)
		}
		if path == "" {
			return nil
		}
		records = muselog.ReadRecords(path)
		return muselog.CallsFromRecords(records)
	}
	var calls []muselog.Call
	if provider != "echo" {
		calls = read()
		// Read the log even after a timeout or Ctrl+C so
		// finished calls are kept. Only wait for a late flush
		// when the run exited cleanly.
		if len(calls) == 0 && proc.ExitCode == 0 {
			for i := 0; i < 10; i++ {
				time.Sleep(500 * time.Millisecond)
				if calls = read(); len(calls) > 0 {
					break
				}
			}
		}
	} else {
		read()
	}
	if calls == nil {
		calls = []muselog.Call{}
	}
	sid := sessionID
	return Result{
		SessionID: &sid, WallMS: proc.WallMS, ExitCode: proc.ExitCode,
		TimedOut: proc.TimedOut, Interrupted: proc.Interrupted,
		ApprovalStop: proc.ApprovalStop,
		Reply:        reply, Calls: ToReportCalls(calls),
		Timeline: ToReportTimeline(muselog.TimelineRows(records)),
		Command:  &command, UsageModel: usageModel,
		NeedsApproval: proc.NeedsApproval, AllowanceEnd: allowanceEnd, records: records,
	}
}

// ToReportCalls converts harvested calls to report shape.
func ToReportCalls(calls []muselog.Call) []report.Call {
	out := make([]report.Call, 0, len(calls))
	for _, c := range calls {
		retries := c.Retries
		out = append(out, report.Call{
			Model: c.Model, DurationMS: c.DurationMS, InputTokens: c.InputTokens,
			OutputTokens: c.OutputTokens, CachedTokens: c.CachedTokens,
			ReasoningTokens: c.ReasoningTokens, Retries: &retries,
			StalledMS: int64ToFloat(c.StalledMS), StalledPresent: true})
	}
	return out
}

// ToReportTimeline converts muselog timeline rows to report shape.
func ToReportTimeline(rows []muselog.TimelineRow) []report.TimelineRow {
	out := make([]report.TimelineRow, 0, len(rows))
	for _, row := range rows {
		at := row.At
		out = append(out, report.TimelineRow{
			At: &at, Operation: row.Operation,
			DurationMS: int64ToFloat(row.DurationMS), WireMS: row.WireMS})
	}
	return out
}

func int64ToFloat(v *int64) *float64 {
	if v == nil {
		return nil
	}
	f := float64(*v)
	return &f
}
