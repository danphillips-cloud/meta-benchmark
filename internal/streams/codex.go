package streams

import (
	"meta-benchmark/internal/jsonval"
)

// CodexTotals holds aggregate turn usage. It is turn usage, not
// per-call telemetry.
type CodexTotals struct {
	InputTokens     *int64 `json:"input_tokens"`
	CachedTokens    *int64 `json:"cached_tokens"`
	OutputTokens    *int64 `json:"output_tokens"`
	ReasoningTokens *int64 `json:"reasoning_tokens"`
}

// CodexResult is the parsed Codex exec stream. Calls and
// Timeline are always empty: arrival times, items and tool
// events must never be counted as model calls or model time.
type CodexResult struct {
	SessionID     *string
	Reply         string
	Calls         []Call
	Timeline      []TimelineRow
	UsageModel    *string
	Totals        *CodexTotals
	Completed     bool
	ErrorOverride *string
}

// ParseCodexStream parses stamped Codex exec JSONL lines
// without inventing telemetry. The last completed agent
// message is the final answer, not a concatenation.
func ParseCodexStream(stamped []Stamped) CodexResult {
	result := CodexResult{Calls: []Call{}, Timeline: []TimelineRow{}}
	for _, s := range stamped {
		var v any
		if err := jsonval.Decode([]byte(s.Line), &v); err != nil {
			continue
		}
		event, ok := jsonval.Map(v)
		if !ok {
			continue
		}
		switch event["type"] {
		case "thread.started":
			result.SessionID = jsonval.StringPtr(event["thread_id"])
		case "turn.started":
			result.Completed = false
			result.Totals = nil
		case "item.completed":
			item, _ := jsonval.Map(event["item"])
			if item["type"] == "agent_message" {
				if text, isStr := item["text"].(string); isStr {
					result.Reply = text
				}
			}
		case "turn.completed":
			result.Completed = true
			usage, _ := jsonval.Map(event["usage"])
			result.Totals = &CodexTotals{
				InputTokens:     jsonval.Count(usage["input_tokens"]),
				CachedTokens:    jsonval.Count(usage["cached_input_tokens"]),
				OutputTokens:    jsonval.Count(usage["output_tokens"]),
				ReasoningTokens: jsonval.Count(usage["reasoning_output_tokens"]),
			}
		case "turn.failed":
			errorObj, _ := jsonval.Map(event["error"])
			message := jsonval.StringPtr(errorObj["message"])
			if message == nil || *message == "" {
				fallback := "Codex turn failed"
				message = &fallback
			}
			result.ErrorOverride = message
			result.Completed = false
		case "error":
			// Transport errors may be retried. A later
			// turn.completed is the authoritative outcome.
			if message, isStr := event["message"].(string); isStr {
				result.ErrorOverride = &message
			}
		}
	}
	if result.Completed {
		result.ErrorOverride = nil
	}
	return result
}
