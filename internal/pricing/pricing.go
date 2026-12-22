// Package pricing holds published list pricing
// and subscription allowance maths. Nothing here estimates. Any
// missing recorded count gives nil, and the caller shows a dash.
package pricing

import "meta-benchmark/internal/jsonval"

const (
	ListSource  = "https://dev.meta.ai/docs/pricing-rate-limits"
	ListFetched = "2026-12-21"
)

// Rates are USD per million tokens.
type Rates struct {
	InputPerMTok  float64 `json:"input_per_mtok"`
	CachedPerMTok float64 `json:"cached_per_mtok"`
	OutputPerMTok float64 `json:"output_per_mtok"`
}

// Tier prices a request whose input passes a threshold at
// different rates, in full rather than only past the threshold.
type Tier struct {
	OverInputTokens int64 `json:"over_input_tokens"`
	Rates           Rates `json:"rates"`
}

type listPrice struct {
	Rates
	LongContext *Tier
}

// ListPrices is the Meta Model API published list, standard
// mode, as fetched on ListFetched. muse-wonder-full-1.0 has no
// public per-token price and is deliberately absent. Spark
// contributor variants aren't listed either, since Meta removed
// them on 2026-12-16 and requests to them fail.
var ListPrices = map[string]listPrice{
	"muse-wonder-1.0": {Rates: Rates{4.00, 0.20, 20.00}},
	"muse-spark-1.3":  {Rates: Rates{1.25, 0.15, 4.25}},
	"muse-spark-1.2":  {Rates: Rates{1.25, 0.15, 4.25}},
	"muse-spark-1.1":  {Rates: Rates{1.25, 0.15, 4.25}},
	"muse-ember-1.1":  {Rates: Rates{0.07, 0.002, 0.35}},
	"muse-ember-1.0": {Rates: Rates{0.10, 0.004, 0.50},
		LongContext: &Tier{OverInputTokens: 200000, Rates: Rates{0.30, 0.012, 1.50}}},
}

// Listed reports whether Meta publishes a price for model.
func Listed(model string) bool { _, ok := ListPrices[model]; return ok }

// Used is the pricing record stored on a run.
type Used struct {
	InputPerMTok  float64 `json:"input_per_mtok"`
	CachedPerMTok float64 `json:"cached_per_mtok"`
	OutputPerMTok float64 `json:"output_per_mtok"`
	Model         string  `json:"model"`
	Source        string  `json:"source"`
	Fetched       string  `json:"fetched"`
	// LongContext is set only when a call actually crossed the
	// threshold, so the record never claims a tier it didn't use.
	LongContext *Tier `json:"long_context,omitempty"`
}

// Tokens is one set of token counts. A nil field was not recorded.
type Tokens struct {
	Input  *int64
	Cached *int64
	Output *int64
}

// ListCost returns (cost, pricing used) at Meta's list, or
// (nil, nil). One rule covers every path: input includes cached
// tokens, so the fresh part is input minus cached. Strict: any
// needed count missing gives nil.
func ListCost(model string, totals *Tokens, calls []Tokens) (*float64, *Used) {
	price, ok := ListPrices[model]
	if !ok {
		return nil, nil
	}
	charge := func(rates Rates, fresh, cached, out int64) float64 {
		return (float64(fresh)*rates.InputPerMTok +
			float64(cached)*rates.CachedPerMTok +
			float64(out)*rates.OutputPerMTok) / 1000000
	}
	var cost float64
	var crossed *Tier
	switch {
	case price.LongContext != nil:
		// The tier belongs to one request, so aggregate totals
		// can't answer it. A run with no per-call counts gets no
		// cost rather than a guess at which calls crossed.
		if len(calls) == 0 {
			return nil, nil
		}
		for _, c := range calls {
			if c.Input == nil || c.Cached == nil || c.Output == nil {
				return nil, nil
			}
			fresh := *c.Input - *c.Cached
			if fresh < 0 {
				return nil, nil
			}
			rates := price.Rates
			if *c.Input > price.LongContext.OverInputTokens {
				rates, crossed = price.LongContext.Rates, price.LongContext
			}
			cost += charge(rates, fresh, *c.Cached, *c.Output)
		}
	case totals != nil:
		if totals.Input == nil || totals.Cached == nil || totals.Output == nil {
			return nil, nil
		}
		fresh := *totals.Input - *totals.Cached
		if fresh < 0 {
			return nil, nil
		}
		cost = charge(price.Rates, fresh, *totals.Cached, *totals.Output)
	case len(calls) > 0:
		for _, c := range calls {
			if c.Input == nil || c.Cached == nil || c.Output == nil {
				return nil, nil
			}
			fresh := *c.Input - *c.Cached
			if fresh < 0 {
				return nil, nil
			}
			cost += charge(price.Rates, fresh, *c.Cached, *c.Output)
		}
	default:
		return nil, nil
	}
	used := &Used{
		InputPerMTok: price.InputPerMTok, CachedPerMTok: price.CachedPerMTok,
		OutputPerMTok: price.OutputPerMTok, Model: model,
		Source: ListSource, Fetched: ListFetched, LongContext: crossed,
	}
	return &cost, used
}

// Window is one allowance bucket.
type Window struct {
	UsedPercent *float64 `json:"used_percent"`
	ResetsAtMS  *int64   `json:"resets_at_ms"`
}

// Allowance is one normalised snapshot. A nil bucket was missing
// or malformed. The other bucket is kept.
type Allowance struct {
	Window *Window `json:"window"`
	Weekly *Window `json:"weekly"`
}

// Delta is percent movement per bucket. A nil bucket is unknown.
type Delta struct {
	Window *float64 `json:"window"`
	Weekly *float64 `json:"weekly"`
}

func bucket(allowance map[string]any, name string) *Window {
	raw, ok := allowance[name].(map[string]any)
	if !ok {
		return nil
	}
	// Snake case wins when present, even as null, matching
	// dict.get(key, fallback) in Python.
	percentRaw, present := raw["used_percent"]
	if !present {
		percentRaw = raw["usedPercent"]
	}
	resetsRaw, present := raw["resets_at_ms"]
	if !present {
		resetsRaw = raw["resetsAtMs"]
	}
	percent, okPercent := jsonval.Number(percentRaw)
	resets, okResets := jsonval.Number(resetsRaw)
	if !okPercent || !okResets {
		return nil
	}
	resetsMS := int64(resets)
	return &Window{UsedPercent: &percent, ResetsAtMS: &resetsMS}
}

// Snapshot normalises one allowance reading, or returns nil.
// Accepts a muse usage JSON object (allowance nested, camelCase
// fields) or a raw stream allowance object (snake_case), decoded
// as generic JSON. Only when both limits are unusable is there
// no snapshot at all.
func Snapshot(obj any) *Allowance {
	m, ok := obj.(map[string]any)
	if !ok {
		return nil
	}
	allowance := m
	if nested, present := m["allowance"]; present {
		nm, ok := nested.(map[string]any)
		if !ok {
			return nil
		}
		allowance = nm
	}
	window := bucket(allowance, "window")
	weekly := bucket(allowance, "weekly")
	if window == nil && weekly == nil {
		return nil
	}
	return &Allowance{Window: window, Weekly: weekly}
}

// AllowanceDelta returns movement between two snapshots, per
// bucket. A bucket stays nil when a snapshot is missing, when
// the bucket reset in between, or when the percent went down.
func AllowanceDelta(start, end *Allowance) Delta {
	delta := Delta{}
	if start == nil || end == nil {
		return delta
	}
	delta.Window = bucketDelta(start.Window, end.Window)
	delta.Weekly = bucketDelta(start.Weekly, end.Weekly)
	return delta
}

func bucketDelta(before, after *Window) *float64 {
	if before == nil || after == nil {
		return nil
	}
	if before.ResetsAtMS == nil || after.ResetsAtMS == nil ||
		*before.ResetsAtMS != *after.ResetsAtMS {
		return nil
	}
	if before.UsedPercent == nil || after.UsedPercent == nil {
		return nil
	}
	moved := *after.UsedPercent - *before.UsedPercent
	if moved < 0 {
		return nil
	}
	return &moved
}
