package pricing

import (
	"encoding/json"
	"math"
	"os"
	"path/filepath"
	"testing"
)

func i64(v int64) *int64 { return &v }

func loadUsage(t *testing.T) map[string]any {
	t.Helper()
	data, err := os.ReadFile(filepath.Join("..", "..", "testdata", "fixtures", "muse-usage.json"))
	if err != nil {
		t.Fatal(err)
	}
	var obj map[string]any
	if err := json.Unmarshal(data, &obj); err != nil {
		t.Fatal(err)
	}
	return obj
}

func almost(t *testing.T, got *float64, want float64) {
	t.Helper()
	if got == nil || math.Abs(*got-want) > 1e-9 {
		t.Fatalf("cost = %v, want %v", got, want)
	}
}

func TestListCostTotalsSplitFreshAndCached(t *testing.T) {
	// Fresh 700k at $4, cached 300k at $0.20, out 100k at $20.
	cost, used := ListCost("muse-wonder-1.0",
		&Tokens{Input: i64(1000000), Cached: i64(300000), Output: i64(100000)}, nil)
	almost(t, cost, 2.8+0.06+2.0)
	if used == nil || used.Source != ListSource || used.Fetched != "2026-12-21" || used.CachedPerMTok != 0.20 {
		t.Fatalf("used = %+v", used)
	}
}

func TestListCostCallsSubtractCached(t *testing.T) {
	// Input includes cached, so the fresh part is input minus
	// cached: 400k at $4 plus 100k at $0.20, then out 50k at $20.
	calls := []Tokens{
		{Input: i64(500000), Cached: i64(100000), Output: i64(50000)},
		{Input: i64(500000), Cached: i64(0), Output: i64(50000)},
	}
	cost, _ := ListCost("muse-wonder-1.0", nil, calls)
	almost(t, cost, 2.62+3.0)
}

func TestListCostMissingCountIsNone(t *testing.T) {
	model := "muse-wonder-1.0"
	for _, totals := range []*Tokens{
		{Cached: i64(1), Output: i64(1)},
		{Input: i64(1), Output: i64(1)},
		{Input: i64(1), Cached: i64(1)},
		{Input: i64(1), Cached: i64(5), Output: i64(1)}, // fresh < 0
	} {
		if cost, used := ListCost(model, totals, nil); cost != nil || used != nil {
			t.Errorf("totals %+v: got (%v, %v)", totals, cost, used)
		}
	}
	partial := []Tokens{{Input: i64(1), Output: i64(1)}}
	if cost, _ := ListCost(model, nil, partial); cost != nil {
		t.Error("partial calls must give nil")
	}
	if cost, _ := ListCost(model, nil, []Tokens{}); cost != nil {
		t.Error("no calls must give nil")
	}
	// No public price. Never borrowed from the other model.
	full := &Tokens{Input: i64(10), Cached: i64(0), Output: i64(10)}
	if cost, _ := ListCost("muse-wonder-full-1.0", full, nil); cost != nil {
		t.Error("unpriced model must give nil")
	}
}

func wantWindow(t *testing.T, w *Window, percent float64, resets int64) {
	t.Helper()
	if w == nil || w.UsedPercent == nil || *w.UsedPercent != percent ||
		w.ResetsAtMS == nil || *w.ResetsAtMS != resets {
		t.Fatalf("window = %+v, want %v/%v", w, percent, resets)
	}
}

func TestAllowanceSnapshotBothShapes(t *testing.T) {
	snap := Snapshot(loadUsage(t))
	if snap == nil {
		t.Fatal("want a snapshot from the CLI fixture")
	}
	wantWindow(t, snap.Window, 12, 1793554337000)
	wantWindow(t, snap.Weekly, 52, 1793577600000)

	stream := map[string]any{
		"tier": nil, "as_of_ms": 333.0, "source": "stream",
		"window": map[string]any{"used_percent": 3.0, "resets_at_ms": 111.0},
		"weekly": map[string]any{"used_percent": 19.0, "resets_at_ms": 222.0},
	}
	snap = Snapshot(stream)
	wantWindow(t, snap.Window, 3, 111)
	wantWindow(t, snap.Weekly, 19, 222)

	if Snapshot(nil) != nil || Snapshot(map[string]any{}) != nil {
		t.Error("empty input must give nil")
	}

	// A malformed limit is nil on its own. The other is kept.
	partial := loadUsage(t)
	delete(partial["allowance"].(map[string]any), "weekly")
	snap = Snapshot(partial)
	wantWindow(t, snap.Window, 12, 1793554337000)
	if snap.Weekly != nil {
		t.Error("missing weekly must stay nil")
	}

	partial = loadUsage(t)
	partial["allowance"].(map[string]any)["window"].(map[string]any)["usedPercent"] = "12"
	snap = Snapshot(partial)
	if snap.Window != nil {
		t.Error("string percent must lose the bucket")
	}
	wantWindow(t, snap.Weekly, 52, 1793577600000)

	partial = loadUsage(t)
	partial["allowance"] = map[string]any{"window": map[string]any{"usedPercent": "x"}}
	if Snapshot(partial) != nil {
		t.Error("both limits unusable must give nil")
	}
}

func win(percent float64, resets int64) *Window {
	return &Window{UsedPercent: &percent, ResetsAtMS: &resets}
}

func TestAllowanceDeltaAndResetGuard(t *testing.T) {
	start := &Allowance{Window: win(10, 100), Weekly: win(50, 200)}
	end := &Allowance{Window: win(12, 100), Weekly: win(51, 200)}
	d := AllowanceDelta(start, end)
	if d.Window == nil || *d.Window != 2 || d.Weekly == nil || *d.Weekly != 1 {
		t.Fatalf("delta = %+v", d)
	}
	d = AllowanceDelta(start, start)
	if *d.Window != 0 || *d.Weekly != 0 {
		t.Fatalf("same snapshot delta = %+v, want zeros", d)
	}
	reset := &Allowance{Window: win(1, 900), Weekly: win(51, 200)}
	d = AllowanceDelta(start, reset)
	if d.Window != nil || d.Weekly == nil || *d.Weekly != 1 {
		t.Fatalf("reset delta = %+v", d)
	}
	down := &Allowance{Window: win(9, 100), Weekly: win(51, 200)}
	d = AllowanceDelta(start, down)
	if d.Window != nil {
		t.Fatalf("downward percent must give nil, got %+v", d)
	}
	// Delta still lands for a surviving limit alone.
	lone := &Allowance{Window: win(10, 100)}
	d = AllowanceDelta(lone, end)
	if d.Window == nil || *d.Window != 2 || d.Weekly != nil {
		t.Fatalf("lone delta = %+v", d)
	}
	if d := AllowanceDelta(nil, end); d.Window != nil || d.Weekly != nil {
		t.Fatal("missing start must give an empty delta")
	}
	if d := AllowanceDelta(start, nil); d.Window != nil || d.Weekly != nil {
		t.Fatal("missing end must give an empty delta")
	}
}

func TestListCostSparkAndEmber(t *testing.T) {
	// Spark shares one price across 1.1 to 1.3, standard mode.
	for _, model := range []string{"muse-spark-1.3", "muse-spark-1.2", "muse-spark-1.1"} {
		cost, used := ListCost(model,
			&Tokens{Input: i64(1000000), Cached: i64(200000), Output: i64(100000)}, nil)
		almost(t, cost, 0.8*1.25+0.2*0.15+0.1*4.25)
		if used == nil || used.LongContext != nil {
			t.Fatalf("%s used = %+v", model, used)
		}
	}
	cost, _ := ListCost("muse-ember-1.1",
		&Tokens{Input: i64(1000000), Cached: i64(500000), Output: i64(1000000)}, nil)
	almost(t, cost, 0.5*0.07+0.5*0.002+0.35)
	for _, model := range []string{"muse-spark-1.3-contributor", "muse-wonder-full-1.0", "claude-sonnet-5-5"} {
		if Listed(model) {
			t.Errorf("%s must not carry a Meta list price", model)
		}
	}
}

func TestListCostEmber10TiersPerRequest(t *testing.T) {
	// Exactly 200K stays in the lower tier. One token more bills
	// the whole request at long-context rates, cached included.
	// Input already includes cached, so the 50k cached leaves
	// 150k fresh in each request below.
	at := []Tokens{{Input: i64(200000), Cached: i64(50000), Output: i64(10000)}}
	cost, used := ListCost("muse-ember-1.0", nil, at)
	almost(t, cost, (150000*0.10+50000*0.004+10000*0.50)/1e6)
	if used.LongContext != nil {
		t.Error("a run that didn't cross must not claim the tier")
	}
	over := []Tokens{{Input: i64(200001), Cached: i64(50000), Output: i64(10000)}}
	cost, used = ListCost("muse-ember-1.0", nil, over)
	almost(t, cost, (150001*0.30+50000*0.012+10000*1.50)/1e6)
	if used.LongContext == nil || used.LongContext.OverInputTokens != 200000 {
		t.Fatalf("used = %+v", used.LongContext)
	}
	// Mixed calls price each request at its own tier.
	cost, _ = ListCost("muse-ember-1.0", nil, append(at, over...))
	almost(t, cost, (150000*0.10+50000*0.004+10000*0.50+150001*0.30+50000*0.012+10000*1.50)/1e6)
	// Aggregate totals can't say which calls crossed, and totals
	// don't rescue missing per-call counts.
	totals := &Tokens{Input: i64(400000), Cached: i64(100000), Output: i64(20000)}
	if cost, _ := ListCost("muse-ember-1.0", totals, nil); cost != nil {
		t.Error("tiered totals alone must give nil")
	}
	partial := []Tokens{{Input: i64(1), Output: i64(1)}}
	if cost, _ := ListCost("muse-ember-1.0", totals, partial); cost != nil {
		t.Error("partial tiered calls must give nil")
	}
	cost, _ = ListCost("muse-ember-1.0", totals, at)
	almost(t, cost, (150000*0.10+50000*0.004+10000*0.50)/1e6)
}
