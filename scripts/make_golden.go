//go:build ignore

// Command make_golden builds the golden fixtures. Run it from
// the repo root:
//
//	go run scripts/make_golden.go
//
// It writes a controlled muse-runs set under
// testdata/golden/runs/, one standalone report.json golden, and
// api_logs.json produced by the server's own ReadLogs pointed at
// that set. Regenerate only after a deliberate contract change,
// and review the diff like a contract change.
//
// Session ids are fake and the sessions directory points at an
// empty folder, so ReadLogs adds no live enrichment. Dates are
// in the past, so the one running entry is stale forever.
package main

import (
	"fmt"
	"log"
	"maps"
	"os"
	"path/filepath"
	"testing/fstest"

	"meta-benchmark/internal/jsonval"
	"meta-benchmark/internal/server"
)

const (
	at  = "2026-01-01T00:00:00+00:00"
	fin = "2026-01-01T00:00:05+00:00"
)

type report = map[string]any

func decode(text string) report {
	var m report
	if err := jsonval.Decode([]byte(text), &m); err != nil {
		log.Fatal(err)
	}
	return m
}

// base is one report with every report key. Overrides arrive as
// JSON, so number spellings such as 4.0 survive exactly.
func base(runID, provider, overrides string) report {
	r := decode(`{
		"tool_ms": null, "approval_ms": null, "muse_ms": null,
		"context_mode": "bare", "comparison_id": null, "round": null,
		"compare_mode": null, "suite_id": null, "suite_prompt": null,
		"billing_mode": null, "needs_approval_tool": null,
		"status": "completed", "timeout_seconds": 300,
		"command": "fixture command", "wall_ms": 1000, "exit_code": 0,
		"reply": "fixture reply", "calls": [], "timeline": [],
		"api_ms": null, "ttft_ms": null, "num_turns": null,
		"cost_usd": null, "cost_source": null, "pricing": null,
		"allowance_start": null, "allowance_end": null,
		"allowance_delta": null, "totals": null,
		"task_validation": null, "metrics_unavailable": false,
		"error": null, "turn_index": null, "raced": false}`)
	for k, v := range map[string]any{
		"at": at, "finished_at": fin, "run_id": runID,
		"prompt": "fixture prompt", "model": "fixture-model",
		"provider": provider, "session_id": "session-" + runID,
		"requested_model": "fixture-model",
		"harness_version": "fixture-harness-1",
	} {
		r[k] = v
	}
	if overrides != "" {
		maps.Copy(r, decode(overrides))
	}
	return r
}

func fixtures() (reports, index []report) {
	rich := base("20260101-000001-c0ffee", "meta", `{
		"model": "muse-wonder-1.0", "suite_id": "suite-a",
		"suite_prompt": "golden prompt", "tool_ms": 334.147,
		"approval_ms": 0, "muse_ms": 2978.853, "wall_ms": 5000,
		"ttft_ms": 123,
		"calls": [
			{"model": null, "duration_ms": 400, "input_tokens": 1000,
			 "output_tokens": 50, "cached_tokens": 800,
			 "reasoning_tokens": null, "retries": 0, "stalled_ms": null},
			{"model": "muse-wonder-1.0", "duration_ms": 600.5,
			 "input_tokens": 1200, "output_tokens": 70,
			 "cached_tokens": 900, "reasoning_tokens": 10,
			 "retries": 1, "stalled_ms": 250}],
		"allowance_start": {
			"window": {"used_percent": 1, "resets_at_ms": 1793763857000},
			"weekly": {"used_percent": 0, "resets_at_ms": 1794182400000}},
		"allowance_end": {
			"window": {"used_percent": 3, "resets_at_ms": 1793763857000},
			"weekly": {"used_percent": 0, "resets_at_ms": 1794182400000}},
		"allowance_delta": {"window": 2, "weekly": null},
		"task_validation": {"status": "passed", "checks": [
			{"check": "reply_contains", "value": "pong", "passed": true}]}}`)
	rich["timeline"] = decodeList(fmt.Sprintf(`[
		{"at": null, "operation": "system init", "duration_ms": 10, "wire_ms": null},
		{"at": %q, "operation": "assistant", "duration_ms": 400, "wire_ms": 400},
		{"at": %q, "operation": "result", "duration_ms": null, "wire_ms": null}]`, at, fin))

	failed := base("20260101-000002-fa11ed", "claude-code", `{
		"status": "failed", "exit_code": 1,
		"error": "API Error: fixture failure", "wall_ms": 1416,
		"api_ms": 900, "num_turns": 1, "cost_usd": 0.0123,
		"cost_source": "list",
		"calls": [{"model": "muse-wonder-1.0", "duration_ms": null,
			"input_tokens": 10, "output_tokens": 0, "cached_tokens": 0,
			"reasoning_tokens": null}],
		"pricing": {"input_per_mtok": 4.0, "cached_per_mtok": 0.2,
			"output_per_mtok": 20.0, "model": "muse-wonder-1.0",
			"source": "fixture pricing", "fetched": "2026-01-01"},
		"totals": {"input_tokens": 10, "output_tokens": 0,
			"cached_tokens": 0, "cache_creation_tokens": 0}}`)
	failed["timeline"] = decodeList(fmt.Sprintf(
		`[{"at": %q, "operation": "result", "duration_ms": 4, "wire_ms": null}]`, at))

	echo := base("20260101-000003-ec4000", "echo", `{
		"wall_ms": 5, "command": "fixture echo",
		"metrics_unavailable": true, "session_id": null}`)
	codex := base("20260101-000004-c0de00", "codex", `{
		"wall_ms": 8000, "reasoning_effort": "medium",
		"totals": {"input_tokens": 500, "output_tokens": 60,
			"cached_tokens": 100, "reasoning_tokens": 40}}`)
	stale := base("20260101-000005-57a1e0", "meta", `{
		"status": "running", "finished_at": null, "session_id": null,
		"timeout_seconds": 60, "command": null, "wall_ms": null,
		"exit_code": null, "reply": ""}`)
	retro := base("20260101-000006-re7r00", "muse-retro", `{
		"wall_ms": 500, "exit_code": null, "turn_index": 3,
		"outcome_recorded": false, "calls_started_before_turn": 2,
		"tool_ms": 10, "approval_ms": 0, "muse_ms": 20,
		"calls": [
			{"model": null, "duration_ms": 300, "input_tokens": 100,
			 "output_tokens": 10, "cached_tokens": 0,
			 "reasoning_tokens": null, "retries": 0, "stalled_ms": null},
			{"model": null, "duration_ms": 300, "input_tokens": 110,
			 "output_tokens": 12, "cached_tokens": 0,
			 "reasoning_tokens": null, "retries": 0, "stalled_ms": null}]}`)
	// Legacy direct-API shape: the first call has no
	// cache_creation_tokens key at all, so its input tokens are
	// unknown and the run total is unknown. The second call
	// carries the key as null, so its input tokens do count as
	// the last call.
	anthropic := base("20260101-000007-an7h00", "anthropic", `{
		"wall_ms": 900,
		"calls": [
			{"model": "claude-fixture", "duration_ms": 250,
			 "input_tokens": 999, "output_tokens": 11,
			 "cached_tokens": null, "reasoning_tokens": null},
			{"model": "claude-fixture", "duration_ms": 300,
			 "input_tokens": 500, "output_tokens": 9,
			 "cached_tokens": null, "reasoning_tokens": null,
			 "cache_creation_tokens": null}]}`)
	// The rich run also appears first as a running summary, the
	// way the runner registers a run before it finishes. The
	// last entry wins.
	running := base(rich["run_id"].(string), "meta", `{
		"status": "running", "finished_at": null, "session_id": null,
		"command": null, "wall_ms": null, "exit_code": null, "reply": ""}`)
	for _, k := range []string{"model", "suite_id", "suite_prompt"} {
		running[k] = rich[k]
	}
	reports = []report{rich, failed, echo, codex, retro, anthropic}
	// Index order puts the rich run last among deduped runs, so
	// ReadLogs picks it as the selected run.
	index = []report{stale, echo, failed, codex, retro, anthropic, running, rich}
	return reports, index
}

func decodeList(text string) []any {
	var v []any
	if err := jsonval.Decode([]byte(text), &v); err != nil {
		log.Fatal(err)
	}
	return v
}

func write(path string, value any) {
	body, err := jsonval.MarshalIndent(value)
	if err != nil {
		log.Fatal(err)
	}
	if err := os.WriteFile(path, body, 0o644); err != nil {
		log.Fatal(err)
	}
}

func main() {
	here := filepath.Join("testdata", "golden")
	runs := filepath.Join(here, "runs")
	reports, index := fixtures()
	for _, r := range reports {
		dir := filepath.Join(runs, r["run_id"].(string))
		if err := os.MkdirAll(dir, 0o755); err != nil {
			log.Fatal(err)
		}
		write(filepath.Join(dir, "report.json"), r)
	}
	var lines []byte
	for _, r := range index {
		summary := maps.Clone(r)
		delete(summary, "timeline")
		body, err := jsonval.Marshal(summary)
		if err != nil {
			log.Fatal(err)
		}
		lines = append(append(lines, body...), '\n')
	}
	if err := os.WriteFile(filepath.Join(runs, "index.jsonl"), lines, 0o644); err != nil {
		log.Fatal(err)
	}
	write(filepath.Join(here, "report.json"), reports[0])

	empty, err := os.MkdirTemp("", "golden-sessions-")
	if err != nil {
		log.Fatal(err)
	}
	defer os.RemoveAll(empty)
	_ = os.Setenv("MUSE_SESSIONS_DIR", empty)
	srv := server.New(server.Config{DataDir: runs, WebFS: fstest.MapFS{}})
	write(filepath.Join(here, "api_logs.json"), srv.ReadLogs(""))
	fmt.Println("golden fixtures written under", here)
}
