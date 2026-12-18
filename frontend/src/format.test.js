import { test } from "node:test";
import assert from "node:assert/strict";
import {
  comparisonHref, samePromptRuns, rangeText, outputSpeed, fmtSpeed, deltaTone, canCompare, selectionHint, toggleAllIds, DID_NOT_COMPLETE, STATUSES, META_MODELS, breadcrumb, needsScroll, recentRuns, runLabel, activeFilterChips, allowanceBig, allowanceDetail, allowanceHoverText, allowanceInfoLines, allowanceRows, buildRunsQuery, chartData, compareSessions, costNote, costReason, costUnit, explainLines, fastestOf, wallStats, filterOptions, filterSessions, fmt, fmtAllowance, fmtCost, fmtResetClock, fmtSec, hasSharedFilters, inDateRange, infoPanelNext, infoPanelOpen, isLongPrompt, planDeltaText, planUsageTotalText, promptPreview, runCostText, sharedFilterCount, shouldCloseFilterPanelOnEscape, shouldCloseTourOnEscape, syncedFilterPanelOpen, visibleCost,
  brushCentered, brushKey, brushPan, brushResize, brushResizeAt, brushWindow, chartKeyIndex, clampBrush, gripPositions, latestOnly, tipPosition, diagnoseRun, fmtTickSec, labelIndexes, linearTicks, liveStateText, dataSignature, median, metricSummary, taskCheckText, overviewScope, parseReplayStart, parseRunsQuery, parseSharedFilters, perCallSeries, raceProgress, radarMatrix, radarReport, replayAt, replayLabel, replayPair, replaySeries, reproPack, runCard, runMode, selectedRunFacts, showBrush, toolTotals, usualBaseline, walkthroughSeen, walkthroughSteps, markWalkthroughSeen, nextRunsSort, xrayFirstLanes, xrayHeadline, xrayLaneName, xrayLines, xraySeries,
} from "./format.js";

const S = (over) => ({
  run_id: "r1", at: "2026-01-01T00:00:00+00:00", prompt: "hello world",
  provider: "meta", model: "muse-wonder-1.0", compare_mode: null,
  status: "completed", calls: 2, wall_ms: 100, model_ms: 80,
  overhead_ms: 20, ...over,
});

test("visibleCost hides reported muse cost, shows computed and plain", () => {
  assert.equal(visibleCost(null), null);
  assert.equal(visibleCost(S({ cost_usd: null })), null);
  assert.equal(visibleCost(S({ cost_usd: 1.5, cost_source: "reported" })), null);
  assert.equal(visibleCost(S({ cost_usd: 1.5 })), null);
  assert.equal(visibleCost(S({ provider: "anthropic", cost_usd: 1.5, cost_source: "computed" })), 1.5);
  assert.equal(visibleCost(S({ provider: "claude-code", model: "claude-sonnet-5-5", cost_usd: 2, cost_source: "reported" })), 2);
  // A subscription run never shows USD, even an old record that
  // stored a cost at the user's rates. Echo never shows USD either.
  assert.equal(visibleCost(S({ provider: "meta", cost_usd: 1.5, cost_source: "computed" })), null);
  assert.equal(visibleCost(S({ provider: "echo", cost_usd: 1.5, cost_source: "computed" })), null);
  assert.equal(fmtCost(null), "–");
  assert.equal(fmtCost(0.01084), "$0.0108");
  assert.equal(costNote(S({ provider: "anthropic", cost_usd: 1, cost_source: "computed" })), "at your rates");
  assert.equal(costNote(S({ provider: "claude-code", cost_usd: 1, cost_source: "reported" })), "not a Meta price, hidden");
  assert.equal(costNote(S({ cost_usd: 1, cost_source: "computed" })), "not billed in USD");
  assert.equal(costNote(S({ cost_usd: null })), "not recorded");
  assert.equal(visibleCost(S({ provider: "anthropic", cost_usd: 1.5, cost_source: "list" })), 1.5);
  assert.equal(costNote(S({ provider: "anthropic", cost_usd: 1, cost_source: "list" })), "at Meta list");
});

test("run cost text, units and dash reasons", () => {
  const resetMs = new Date(2026, 0, 1, 16, 12).getTime();
  const snap = { window: { used_percent: 10, resets_at_ms: 100 }, weekly: { used_percent: 50, resets_at_ms: 200 } };
  assert.equal(fmtAllowance(null), "–");
  assert.equal(fmtAllowance({ window: null, weekly: null }), "–");
  assert.equal(fmtAllowance({ window: 2, weekly: 1 }), "+2% short-term · +1% weekly");
  assert.equal(fmtAllowance({ window: 0, weekly: null }), "+0% short-term · – weekly");
  assert.equal(fmtAllowance({ window: 2.5, weekly: 1 }), "+2.5% short-term · +1% weekly");
  assert.equal(fmtResetClock(resetMs), "4:12 pm");
  assert.equal(fmtResetClock(new Date(2026, 0, 1, 0, 5).getTime()), "12:05 am");
  assert.equal(fmtResetClock(null), null);
  const start = { window: { used_percent: 12, resets_at_ms: resetMs }, weekly: { used_percent: 52, resets_at_ms: 999 } };
  const end = { window: { used_percent: 14, resets_at_ms: resetMs }, weekly: { used_percent: 53, resets_at_ms: 999 } };
  // Card big value: short-term movement only, weekly as fallback.
  assert.deepEqual(allowanceBig(S({
    allowance_start: start, allowance_end: end,
    allowance_delta: { window: 2, weekly: 1 },
  })), { value: "+2%", unit: "short-term" });
  assert.deepEqual(allowanceBig(S({
    allowance_start: start, allowance_end: start,
    allowance_delta: { window: 0, weekly: 0 },
  })), { value: "under 1%", unit: "short-term" });
  assert.deepEqual(allowanceBig(S({
    allowance_start: start, allowance_end: end,
    allowance_delta: { window: null, weekly: 1 },
  })), { value: "+1%", unit: "weekly" });
  assert.equal(allowanceBig(S({})), null);
  assert.equal(allowanceBig(S({
    allowance_delta: { window: null, weekly: null },
  })), null);
  // Card detail line: the other limit, plus the reset clock.
  assert.equal(allowanceDetail(S({
    allowance_start: start, allowance_end: end,
    allowance_delta: { window: 2, weekly: 1 },
  })), "Weekly +1% · short-term resets 4:12 pm");
  assert.equal(allowanceDetail(S({
    allowance_start: start, allowance_end: start,
    allowance_delta: { window: 0, weekly: 0 },
  })), "Weekly under 1% · short-term resets 4:12 pm");
  assert.equal(allowanceDetail(S({
    allowance_start: start, allowance_end: end,
    allowance_delta: { window: null, weekly: 1 },
  })), "Short-term – · No usage reading was recorded for this limit");
  // A changed reset time on that limit is a real reset.
  const resetEnd = { ...end, window: { used_percent: 3, resets_at_ms: resetMs + 18000000 } };
  assert.equal(allowanceDetail(S({
    allowance_start: start, allowance_end: resetEnd,
    allowance_delta: { window: null, weekly: 1 },
  })), "Short-term – · A usage limit reset during this run");
  assert.equal(allowanceDetail(S({})), "");
  // Equal readings say "under 1%", never "+0%".
  assert.equal(fmtAllowance({ window: 0, weekly: 0 }, { window: true, weekly: true }), "under 1% short-term · under 1% weekly");
  assert.equal(runCostText(S({
    allowance_start: start, allowance_end: start,
    allowance_delta: { window: 0, weekly: 0 },
  })), "under 1% short-term · under 1% weekly");
  // The two mini-table rows, resets clock on the short-term row only.
  const rows = allowanceRows(S({
    allowance_start: start, allowance_end: end,
    allowance_delta: { window: 2, weekly: 1 },
  }));
  assert.deepEqual(rows, [
    { label: "Short-term limit", range: "12% → 14%", moved: "+2%", resets: "4:12 pm", reason: null },
    { label: "Weekly limit", range: "52% → 53%", moved: "+1%", resets: null, reason: null },
  ]);
  const equalRows = allowanceRows(S({
    allowance_start: start, allowance_end: start,
    allowance_delta: { window: 0, weekly: 0 },
  }));
  assert.equal(equalRows[0].range, "12% → 12%");
  assert.equal(equalRows[0].moved, "under 1%");
  assert.equal(equalRows[1].moved, "under 1%");
  const missingRows = allowanceRows(S({
    allowance_start: start, allowance_end: end,
    allowance_delta: { window: 2, weekly: null },
  }));
  assert.equal(missingRows[1].moved, "–");
  assert.equal(missingRows[1].reason, "No usage reading was recorded for this limit");
  // Info lines and hover text.
  assert.deepEqual(allowanceInfoLines(S({})), [
    "Your Muse plan has a short-term limit and a weekly limit.",
    "These show how far each moved while this run ran.",
    "The muse usage command calls the short-term one Window.",
    "Other Muse use at the same time counts too.",
  ]);
  assert.equal(allowanceInfoLines(S({ raced: true })).length, 5);
  assert.equal(allowanceHoverText(S({
    allowance_start: start, allowance_end: end,
    allowance_delta: { window: 2, weekly: 1 },
  })), "Short-term limit: 12% → 14% · +2% · resets 4:12 pm\nWeekly limit: 52% → 53% · +1%\nOther Muse use at the same time counts too.");
  // Panel toggle. Desktop: hover opens, click pins so it stays open
  // after the mouse leaves, a second click closes it.
  let panel = { pinned: false, hover: false };
  assert.equal(infoPanelOpen(panel), false);
  panel = infoPanelNext(panel, "hover-in");
  assert.equal(infoPanelOpen(panel), true);
  panel = infoPanelNext(panel, "click");
  assert.deepEqual(panel, { pinned: true, hover: true });
  panel = infoPanelNext(panel, "hover-out");
  assert.equal(infoPanelOpen(panel), true);
  panel = infoPanelNext(panel, "hover-in");
  panel = infoPanelNext(panel, "click");
  assert.deepEqual(panel, { pinned: false, hover: false });
  assert.equal(infoPanelOpen(panel), false);
  // Touch: a tap fires hover-in then click. One tap opens it,
  // a second tap closes it.
  panel = infoPanelNext(infoPanelNext(panel, "hover-in"), "click");
  assert.equal(infoPanelOpen(panel), true);
  panel = infoPanelNext(infoPanelNext(panel, "hover-in"), "click");
  assert.equal(infoPanelOpen(panel), false);
  // Keyboard: Enter is a click with no hover.
  panel = infoPanelNext(panel, "click");
  assert.deepEqual(panel, { pinned: true, hover: false });
  panel = infoPanelNext(panel, "click");
  assert.equal(infoPanelOpen(panel), false);
  panel = infoPanelNext(panel, "click");
  panel = infoPanelNext(panel, "hover-out");
  assert.equal(infoPanelOpen(panel), true);
  panel = infoPanelNext(panel, "escape");
  assert.equal(infoPanelOpen(panel), false);
  panel = infoPanelNext(panel, "click");
  panel = infoPanelNext(panel, "outside");
  assert.equal(infoPanelOpen(panel), false);
  panel = infoPanelNext(panel, "hover-in");
  panel = infoPanelNext(panel, "blur-out");
  assert.equal(infoPanelOpen(panel), false);
  assert.equal(infoPanelNext(panel, "bogus"), panel);
  // Plan usage totals: per-limit sums with per-limit run counts.
  const totalSessions = [
    S({ allowance_delta: { window: 2, weekly: 1 } }),
    S({ allowance_delta: { window: 2, weekly: null } }),
    S({ allowance_delta: { window: null, weekly: 5 } }),
    S({ allowance_delta: { window: 9, weekly: 9 }, raced: true }),
    S({}),
  ];
  assert.equal(planUsageTotalText(totalSessions),
    "+4% short-term over 2 run(s) · +6% weekly over 2 run(s) · 1 raced run(s) left out");
  assert.equal(planUsageTotalText([
    S({ allowance_delta: { window: 0, weekly: 0 } }),
  ]), "+0% short-term over 1 run(s) · +0% weekly over 1 run(s)");
  assert.equal(planUsageTotalText([]), "–");
  assert.equal(planUsageTotalText([
    S({ allowance_delta: { window: 3, weekly: 3 }, raced: true }),
  ]), "– · 1 raced run(s) left out");
  assert.equal(planUsageTotalText([
    S({ allowance_delta: { window: null, weekly: 4 } }),
  ]), "+4% weekly over 1 run(s)");
  // Plan delta in points. Mixed units never subtract.
  assert.equal(planDeltaText(
    S({ allowance_delta: { window: 5 } }),
    S({ allowance_delta: { window: 2 } })), "+3 pts");
  assert.equal(planDeltaText(
    S({ allowance_delta: { window: 2 } }),
    S({ allowance_delta: { window: 5 } })), "-3 pts");
  assert.equal(planDeltaText(
    S({ allowance_delta: { window: 2 } }),
    S({ allowance_delta: { window: 2 } })), "0 pts");
  assert.equal(planDeltaText(
    S({ provider: "anthropic", cost_usd: 1 }),
    S({ allowance_delta: { window: 2 } })), null);
  assert.equal(planDeltaText(S({}), S({})), null);
  assert.equal(costUnit(S({ provider: "anthropic" })), "usd");
  assert.equal(costUnit(S({ provider: "meta" })), "allowance");
  assert.equal(costUnit(S({ provider: "echo" })), "none");
  // Recorded USD wins, then allowance, then a dash.
  assert.equal(runCostText(S({ provider: "claude-code", cost_usd: 1.25, cost_source: "list" })), "$1.2500");
  assert.equal(runCostText(S({ allowance_delta: { window: 2, weekly: 1 } })), "+2% short-term · +1% weekly");
  assert.equal(runCostText(S({})), "–");
  assert.match(allowanceHoverText(S({
    allowance_start: start, allowance_end: end,
    allowance_delta: { window: 2, weekly: 1 }, raced: true,
  })), /movements overlap/);
  // Every dash carries its own reason.
  assert.equal(costReason(S({ provider: "echo" })), "Echo runs bill nothing");
  assert.equal(costReason(S({ provider: "anthropic", model: "muse-wonder-full-1.0" })), "No public price for muse-wonder-full-1.0");
  assert.equal(costReason(S({ provider: "anthropic", input_tokens: null, output_tokens: 1 })), "A token count was not recorded");
  assert.equal(costReason(S({ provider: "anthropic", input_tokens: 10, output_tokens: 1 })), "No list cost recorded for this run");
  assert.equal(costReason(S({ provider: "claude-code", status: "running" })), "Cost lands when the run finishes");
  assert.equal(costReason(S({ provider: "anthropic", status: "running" })), "Cost lands when the run finishes");
  assert.equal(costReason(S({ provider: "claude-code", cost_usd: 9.5, cost_source: "reported" })), "Claude Code priced this from Anthropic's list. That is not a Meta price, so it is hidden");
  assert.equal(costReason(S({})), "No usage reading was recorded for this run");
  assert.equal(costReason(S({ status: "running", allowance_start: snap })), "Usage for this run lands when it finishes");
  // Both readings present with the same reset times is not a reset.
  assert.equal(costReason(S({ allowance_start: snap, allowance_end: snap, allowance_delta: { window: null, weekly: null } })), "No usage reading was recorded for this run");
  const snapReset = { ...snap, window: { used_percent: 1, resets_at_ms: 500 } };
  assert.equal(costReason(S({ allowance_start: snap, allowance_end: snapReset, allowance_delta: { window: null, weekly: 0 } })), "A usage limit reset during this run");
  assert.equal(costReason(S({ allowance_start: snap, allowance_end: snapReset }), "weekly"), "No usage reading was recorded for this limit");
  // One limit missing on each side is missing, not a reset.
  const startOnlyWindow = { window: snap.window, weekly: null };
  const endOnlyWeekly = { window: null, weekly: snap.weekly };
  assert.equal(costReason(S({ allowance_start: startOnlyWindow, allowance_end: endOnlyWeekly, allowance_delta: { window: null, weekly: null } })), "No usage reading was recorded for this run");
  assert.equal(costReason(S({ provider: "claude-code", cost_usd: 1, cost_source: "list", pricing: { fetched: "2026-10-31" } })), "At Meta published list. Fetched 2026-10-31");
});

test("isLongPrompt flags long text and many lines only", () => {
  assert.equal(isLongPrompt("what is 2+2"), false);
  assert.equal(isLongPrompt(""), false);
  assert.equal(isLongPrompt(null), false);
  assert.equal(isLongPrompt("x".repeat(300)), false);
  assert.equal(isLongPrompt("x".repeat(301)), true);
  assert.equal(isLongPrompt("one\ntwo\nthree"), false);
  assert.equal(isLongPrompt("one\ntwo\nthree\nfour"), true);
});

test("promptPreview cuts long prompts on a word boundary", () => {
  assert.equal(promptPreview("what is 2+2"), "what is 2+2");
  assert.equal(promptPreview(""), "");
  assert.equal(promptPreview(null), "");
  const long = ("build a game ").repeat(40).trim();
  const preview = promptPreview(long);
  assert.ok(preview.endsWith("…"));
  assert.ok(preview.length <= 281);
  assert.equal(long.startsWith(preview.slice(0, -1)), true);
  assert.equal(preview.slice(0, -1).endsWith(" "), false);
  assert.equal(promptPreview("one\ntwo\nthree\nfour"), "one\ntwo\nthree…");
  assert.equal(promptPreview("x".repeat(400)), "x".repeat(280) + "…");
});

test("honesty basics: missing renders as –, median skips nulls", () => {
  assert.equal(fmt(null), "–");
  assert.equal(median([null, 10, 20]), 15);
  assert.equal(median([null]), null);
});

test("raceProgress shows running legs only, elapsed from recorded start", () => {
  const now = Date.parse("2026-01-01T00:01:00+00:00");
  const rows = raceProgress([
    S({ run_id: "done", status: "completed" }),
    S({ run_id: "run2", status: "running", model: "m2", calls: 3, model_ms: 900, at: "2026-01-01T00:00:30+00:00" }),
    S({ run_id: "run1", status: "running", model: "m1", calls: 1, model_ms: 100, at: "2026-01-01T00:00:00+00:00" }),
    S({ run_id: "run3", status: "running", model: "m3", at: null }),
  ], now);
  assert.deepEqual(rows.map((r) => r.run_id), ["run1", "run2", "run3"]);
  assert.equal(rows[0].leg, "meta/m1");
  assert.equal(rows[0].elapsed_ms, 60000);
  assert.equal(rows[0].calls, 1);
  assert.equal(rows[1].elapsed_ms, 30000);
  assert.equal(rows[1].model_ms, 900);
  assert.equal(rows[2].elapsed_ms, null);
  assert.deepEqual(raceProgress([S({})], now), []);
  assert.deepEqual(raceProgress(null, now), []);
});

test("runMode defaults single runs to 'single'", () => {
  assert.equal(runMode(S({})), "single");
  assert.equal(runMode(S({ compare_mode: "meta" })), "meta");
  assert.equal(runMode(null), "single");
});

test("parseRunsQuery defaults and validation", () => {
  assert.deepEqual(parseRunsQuery(new URLSearchParams("")),
    { q: "", provider: "", model: "", status: "", mode: "", version: "", sort: "at", dir: "desc", from: "", to: "" });
  assert.deepEqual(parseRunsQuery(new URLSearchParams("q=hi&provider=meta&sort=wall_ms&dir=asc")),
    { q: "hi", provider: "meta", model: "", status: "", mode: "", version: "", sort: "wall_ms", dir: "asc", from: "", to: "" });
  // Unknown sort/dir fall back to the safe default, never crash.
  assert.equal(parseRunsQuery(new URLSearchParams("sort=bogus&dir=sideways")).sort, "at");
  // Header clicks cycle first direction, other direction, default.
  // Time starts newest first, so clicking it on the default sort
  // must flip to oldest first, not stay put.
  let st = { ...parseRunsQuery(""), sort: "at", dir: "desc" };
  st = nextRunsSort(st, "at");
  assert.deepEqual([st.sort, st.dir], ["at", "asc"]);
  st = nextRunsSort(st, "at");
  assert.deepEqual([st.sort, st.dir], ["at", "desc"]);
  st = nextRunsSort(st, "cost_usd");
  assert.deepEqual([st.sort, st.dir], ["cost_usd", "asc"]);
  st = nextRunsSort(st, "cost_usd");
  assert.deepEqual([st.sort, st.dir], ["cost_usd", "desc"]);
  st = nextRunsSort(st, "cost_usd");
  assert.deepEqual([st.sort, st.dir], ["at", "desc"]);
  // Every sortable Runs column must survive the URL round trip, or a
  // header click is silently dropped back to the default sort.
  for (const id of ["at", "prompt", "provider_model", "mode", "status", "harness_version", "calls", "wall_ms", "model_ms", "overhead_ms", "cost_usd"]) {
    const q = buildRunsQuery({ ...parseRunsQuery(""), sort: id, dir: "asc" });
    assert.equal(parseRunsQuery(new URLSearchParams(q)).sort, id, id);
  }
  assert.equal(parseRunsQuery(new URLSearchParams("sort=bogus&dir=sideways")).dir, "desc");
  assert.equal(parseRunsQuery("status=failed").status, "failed");
});

test("buildRunsQuery round-trips through parseRunsQuery", () => {
  const state = { q: "hi there", provider: "meta", model: "m1", status: "failed", mode: "claude", version: "1.0", sort: "wall_ms", dir: "asc", from: "2026-01-01", to: "2026-01-31" };
  assert.deepEqual(parseRunsQuery(buildRunsQuery(state)), state);
  // Defaults stay out of the URL so the plain /runs link is clean.
  assert.equal(buildRunsQuery({ q: "", provider: "", model: "", status: "", mode: "", version: "", sort: "at", dir: "desc" }).toString(), "");
  // A non-date string in the URL is dropped, never trusted.
  assert.equal(parseRunsQuery(new URLSearchParams("to=nope")).to, "");
});

test("filterSessions applies every filter, failed rows stay visible", () => {
  const rows = [
    S({ run_id: "a", prompt: "Hello world", status: "completed" }),
    S({ run_id: "b", prompt: "other", provider: "claude-code", model: "claude-x", status: "failed", compare_mode: "claude" }),
    S({ run_id: "c", prompt: "hello again", status: "interrupted", compare_mode: "meta" }),
  ];
  const none = { q: "", provider: "", model: "", status: "", mode: "" };
  assert.equal(filterSessions(rows, none).length, 3);
  assert.deepEqual(filterSessions(rows, { ...none, q: "HELLO" }).map((s) => s.run_id), ["a", "c"]);
  assert.deepEqual(filterSessions(rows, { ...none, provider: "claude-code" }).map((s) => s.run_id), ["b"]);
  assert.deepEqual(filterSessions(rows, { ...none, model: "claude-x" }).map((s) => s.run_id), ["b"]);
  assert.deepEqual(filterSessions(rows, { ...none, status: "failed" }).map((s) => s.run_id), ["b"]);
  assert.deepEqual(filterSessions(rows, { ...none, mode: "meta" }).map((s) => s.run_id), ["c"]);
  assert.deepEqual(filterSessions(rows, { ...none, mode: "single" }).map((s) => s.run_id), ["a"]);
});

test("compareSessions sorts and keeps missing values last both ways", () => {
  const a = S({ run_id: "a", wall_ms: 100, at: "2026-01-01T00:00:00+00:00" });
  const b = S({ run_id: "b", wall_ms: 300, at: "2026-01-03T00:00:00+00:00" });
  const c = S({ run_id: "c", wall_ms: null, at: "2026-01-02T00:00:00+00:00" });
  const asc = [b, c, a].sort((x, y) => compareSessions(x, y, "wall_ms", "asc")).map((s) => s.run_id);
  const desc = [a, c, b].sort((x, y) => compareSessions(x, y, "wall_ms", "desc")).map((s) => s.run_id);
  assert.deepEqual(asc, ["a", "b", "c"]);
  assert.deepEqual(desc, ["b", "a", "c"]);
  const byTime = [a, c, b].sort((x, y) => compareSessions(x, y, "at", "desc")).map((s) => s.run_id);
  assert.deepEqual(byTime, ["b", "c", "a"]);
});

test("compareSessions cost sort groups USD before plan usage", () => {
  const u1 = S({ run_id: "u1", provider: "anthropic", model: "claude-x", cost_usd: 1, cost_source: "reported" });
  const u2 = S({ run_id: "u2", provider: "anthropic", model: "claude-x", cost_usd: 3, cost_source: "reported" });
  const p1 = S({ run_id: "p1", allowance_delta: { window: 2, weekly: 1 } });
  const p2 = S({ run_id: "p2", allowance_delta: { window: 5, weekly: 1 } });
  const none = S({ run_id: "n" });
  const all = [p2, none, u2, p1, u1];
  const asc = [...all].sort((x, y) => compareSessions(x, y, "cost_usd", "asc")).map((s) => s.run_id);
  const desc = [...all].sort((x, y) => compareSessions(x, y, "cost_usd", "desc")).map((s) => s.run_id);
  // USD group first both ways, each group ordered by its own unit.
  assert.deepEqual(asc, ["u1", "u2", "p1", "p2", "n"]);
  assert.deepEqual(desc, ["u2", "u1", "p2", "p1", "n"]);
});

test("shared filters: date range is inclusive and chips list active filters", () => {
  assert.equal(inDateRange("2026-01-15T12:00:00", "2026-01-01", "2026-01-31"), true);
  assert.equal(inDateRange("2026-01-31T23:30:00", "", "2026-01-31"), true);
  assert.equal(inDateRange("2026-02-01T00:30:00", "", "2026-01-31"), false);
  assert.equal(inDateRange("2025-12-31T23:30:00", "2026-01-01", ""), false);
  assert.equal(inDateRange(null, "2026-01-01", ""), false);
  assert.equal(inDateRange(null, "", ""), true);
  const rows = [
    S({ run_id: "a", at: "2026-01-10T10:00:00" }),
    S({ run_id: "b", at: "2026-03-10T10:00:00" }),
  ];
  const none = { q: "", provider: "", model: "", status: "", mode: "" };
  assert.deepEqual(filterSessions(rows, { ...none, from: "2026-01-01", to: "2026-01-31" }).map((s) => s.run_id), ["a"]);
  assert.deepEqual(parseSharedFilters(new URLSearchParams("provider=meta&q=hi&from=2026-01-01")),
    { q: "hi", provider: "meta", model: "", from: "2026-01-01", to: "" });
  assert.equal(hasSharedFilters({ q: "", provider: "", model: "", from: "", to: "" }), false);
  assert.equal(hasSharedFilters({ q: "", provider: "meta", model: "", from: "", to: "" }), true);
  assert.deepEqual(activeFilterChips({ provider: "meta", model: "", q: "hi", from: "2026-01-01", to: "", status: "", mode: "" }).map((c) => c.key),
    ["provider", "q", "date"]);
  assert.deepEqual(activeFilterChips({ provider: "", model: "", q: "", from: "", to: "" }), []);
});

test("sharedFilterCount: shared keys only, date range counts once", () => {
  assert.equal(sharedFilterCount(null), 0);
  assert.equal(sharedFilterCount({ q: "", provider: "", model: "", from: "", to: "" }), 0);
  assert.equal(sharedFilterCount({ q: "", provider: "meta", model: "", from: "", to: "" }), 1);
  assert.equal(sharedFilterCount({ q: "", provider: "", model: "", from: "2026-01-01", to: "2026-01-31" }), 1);
  assert.equal(sharedFilterCount({ q: "hi", provider: "meta", model: "muse-x", from: "2026-01-01", to: "" }), 4);
  assert.equal(sharedFilterCount({ q: "", provider: "", model: "", from: "", to: "", status: "failed", mode: "compare", version: "1.0" }), 0);
});

test("syncedFilterPanelOpen: external filter transitions sync, manual and internal states stay", () => {
  const clean = { q: "", provider: "", model: "", from: "", to: "" };
  const filtered = { ...clean, provider: "meta" };
  const otherFiltered = { ...clean, provider: "claude-code" };
  assert.equal(syncedFilterPanelOpen(clean, filtered, false, false), true);
  assert.equal(syncedFilterPanelOpen(filtered, clean, true, false), false);
  assert.equal(syncedFilterPanelOpen(filtered, otherFiltered, false, false), false);
  assert.equal(syncedFilterPanelOpen(clean, clean, true, false), true);
  assert.equal(syncedFilterPanelOpen(filtered, clean, true, true), true);
  assert.equal(syncedFilterPanelOpen(clean, filtered, false, true), false);
});

test("shouldCloseFilterPanelOnEscape: native controls keep Escape, panel search closes", () => {
  const target = (...matches) => ({
    closest: (selector) => matches.includes(selector) ? {} : null,
  });
  assert.equal(shouldCloseFilterPanelOnEscape(null), false);
  assert.equal(shouldCloseFilterPanelOnEscape(target("#overviewSharedFilters, [data-filter-toggle]")), true);
  assert.equal(shouldCloseFilterPanelOnEscape(target("select, input[type='date']", "#overviewSharedFilters, [data-filter-toggle]")), false);
  assert.equal(shouldCloseFilterPanelOnEscape(target()), false);
});

test("walkthroughSteps: seven steps in issue order with honest routes", () => {
  const populated = walkthroughSteps({ selectedId: "run 1" });
  assert.deepEqual(populated.map((s) => s.key),
    ["terminal", "split", "story", "per-call", "runs", "compare", "timeline"]);
  assert.equal(populated[0].route, null);
  assert.equal(populated[1].route, "/runs/run%201");
  assert.equal(populated[6].route, "/timeline/run%201");
  const empty = walkthroughSteps();
  assert.equal(empty[1].route, "/");
  assert.equal(empty[6].route, "/timeline");
  assert.ok(populated.every((s) => s.title && s.body && s.target));
  assert.match(populated[0].body, /Run meta-benchmark and type a prompt/);
  assert.ok(!populated.some((s) => s.body.includes("./run-muse")));
});

test("walkthroughSteps: story title fits both panels and small targets stay small", () => {
  const steps = walkthroughSteps({});
  assert.equal(steps[2].title, "The story of a run");
  assert.ok(steps[4].target.includes(".runsTable thead"));
  assert.ok(steps[5].target.includes(".panel"));
  assert.ok(steps[6].target.includes("section.panel:nth-of-type(2) .panelHead"));
  assert.ok(!steps.some((s) => s.target === "runs" || s.target === "compare" || s.target === "timeline"));
});

test("shouldCloseTourOnEscape: owned keys pass through, plain targets close", () => {
  const target = (...matches) => ({
    closest: (selector) => matches.includes(selector) ? {} : null,
  });
  assert.equal(shouldCloseTourOnEscape(null), false);
  assert.equal(shouldCloseTourOnEscape({ defaultPrevented: true, target: target() }), false);
  assert.equal(shouldCloseTourOnEscape({ target: target("select, input[type='date']") }), false);
  assert.equal(shouldCloseTourOnEscape({ target: target("#overviewSharedFilters, [data-filter-toggle]") }), false);
  assert.equal(shouldCloseTourOnEscape({ target: target() }), true);
  assert.equal(shouldCloseTourOnEscape({}), true);
});

test("walkthrough seen flag: round trip, missing and throwing storage", () => {
  const store = new Map();
  const fake = {
    getItem: (k) => (store.has(k) ? store.get(k) : null),
    setItem: (k, v) => store.set(k, v),
  };
  assert.equal(walkthroughSeen(fake), false);
  markWalkthroughSeen(fake);
  assert.equal(walkthroughSeen(fake), true);
  assert.equal(walkthroughSeen(null), false);
  const throwing = { getItem() { throw new Error("denied"); }, setItem() { throw new Error("denied"); } };
  assert.equal(walkthroughSeen(throwing), false);
  markWalkthroughSeen(throwing);
});

test("overviewScope: no filter keeps compare-set scoping, a filter overrides it", () => {
  const data = {
    selected: "a",
    sessions: [
      S({ run_id: "a", comparison_id: "set1", provider: "meta" }),
      S({ run_id: "b", comparison_id: "set1", provider: "claude-code", model: "claude-x" }),
      S({ run_id: "c", comparison_id: null, provider: "claude-code", model: "claude-x" }),
    ],
  };
  const plain = overviewScope(data, { q: "", provider: "", model: "", from: "", to: "" });
  assert.deepEqual(plain.runs.map((s) => s.run_id), ["a", "b"]);
  const filtered = overviewScope(data, { q: "", provider: "claude-code", model: "", from: "", to: "" });
  assert.deepEqual(filtered.runs.map((s) => s.run_id), ["b", "c"]);
  assert.match(filtered.label, /^Filtered/);
});

test("chartData: stacked seconds, no model time is overhead only, never estimated", () => {
  const runs = [
    S({ run_id: "new", wall_ms: 10000, model_ms: 8000, overhead_ms: 2000 }),
    S({ run_id: "mid", wall_ms: 5000, model_ms: null, overhead_ms: 5000 }),
    S({ run_id: "old", wall_ms: null, model_ms: null, overhead_ms: null, status: "failed" }),
  ];
  const d = chartData(runs, "mid");
  // Chronological (oldest first), the reverse of the newest-first input.
  assert.deepEqual(d.map((x) => x.run_id), ["old", "mid", "new"]);
  assert.equal(d[2].model_s, 8); assert.equal(d[2].overhead_s, 2);
  assert.equal(d[2].model_s + d[2].overhead_s, 10);
  // No reported model time: model segment is 0, everything is overhead.
  assert.equal(d[1].model_s, 0); assert.equal(d[1].overhead_s, 5);
  assert.equal(d[1].isSelected, true);
  // No wall time: nothing drawn, tooltip values stay null (not 0 s).
  assert.equal(d[0].wall_ms, null); assert.equal(d[0].model_s, 0); assert.equal(d[0].greyed, true);
  assert.equal(fmtSec(2500), "2.500 s"); assert.equal(fmtSec(null), "–");
  assert.equal(showBrush(12), false); assert.equal(showBrush(13), true);
});

test("linearTicks: round steps from zero past the max", () => {
  assert.deepEqual(linearTicks(0), { top: 1, ticks: [0, 1], step: 1 });
  assert.deepEqual(linearTicks(-5), { top: 1, ticks: [0, 1], step: 1 });
  // No recorded values: no ticks, never an invented 0 to 1 axis.
  assert.deepEqual(linearTicks(null), { top: 1, ticks: [], step: 1 });
  assert.deepEqual(linearTicks(null, 4, true), { top: 1, ticks: [], step: 1 });
  // Integer mode (tokens): whole numbers only, even at tiny maxima.
  assert.deepEqual(linearTicks(3, 4, true).ticks, [0, 1, 2, 3]);
  assert.deepEqual(linearTicks(7, 4, true).ticks, [0, 2, 4, 6, 8]);
  assert.ok(linearTicks(250, 4, true).ticks.every((t) => Number.isInteger(t)));
  assert.equal(linearTicks(84.6).step, 25);
  assert.equal(linearTicks(0.9).step, 0.25);
  assert.deepEqual(linearTicks(84.6).ticks, [0, 25, 50, 75, 100]);
  assert.deepEqual(linearTicks(258).ticks, [0, 100, 200, 300]);
  assert.deepEqual(linearTicks(0.4).ticks, [0, 0.1, 0.2, 0.3, 0.4]);
  assert.deepEqual(linearTicks(55631).ticks, [0, 20000, 40000, 60000]);
  assert.equal(linearTicks(10).top, 10);
  const t = linearTicks(3.2);
  assert.equal(t.ticks[0], 0); assert.ok(t.top >= 3.2);
  assert.ok(t.ticks.length <= 7);
});

test("fmtTickSec: decimals follow the step, labels never misstate", () => {
  assert.equal(fmtTickSec(0, 25), "0s");
  assert.equal(fmtTickSec(100, 25), "100s");
  assert.equal(fmtTickSec(2.5, 2.5), "2.5s");
  assert.equal(fmtTickSec(1, 1), "1s");
  // The review cases: a 1 s chart (step 0.25) and a 0.1 s chart (step 0.025).
  assert.deepEqual([0, 0.25, 0.5, 0.75, 1].map((v) => fmtTickSec(v, 0.25)),
    ["0.00s", "0.25s", "0.50s", "0.75s", "1.00s"]);
  assert.deepEqual([0, 0.025, 0.05, 0.075, 0.1].map((v) => fmtTickSec(v, 0.025)),
    ["0.000s", "0.025s", "0.050s", "0.075s", "0.100s"]);
  assert.deepEqual([0, 0.1, 0.2].map((v) => fmtTickSec(v, 0.1)), ["0.0s", "0.1s", "0.2s"]);
  // End to end with linearTicks on sub-second maxima.
  const t1 = linearTicks(0.9);
  assert.deepEqual(t1.ticks.map((v) => fmtTickSec(v, t1.step)),
    ["0.00s", "0.25s", "0.50s", "0.75s", "1.00s"]);
});

test("labelIndexes: first and last always, thinned to fit", () => {
  assert.deepEqual(labelIndexes(0, 600), []);
  assert.deepEqual(labelIndexes(1, 600), [0]);
  assert.deepEqual(labelIndexes(5, 600), [0, 1, 2, 3, 4]);
  // Last sits closer than a label width to its neighbour: it gives way.
  assert.deepEqual(labelIndexes(30, 560), [0, 3, 6, 9, 12, 15, 18, 21, 24, 29]);
  assert.deepEqual(labelIndexes(39, 560), [0, 4, 8, 12, 16, 20, 24, 28, 32, 38]);
  assert.deepEqual(labelIndexes(14, 336), [0, 3, 6, 9, 13]);
  assert.deepEqual(labelIndexes(100, 112), [0, 99]);
  // Wide enough that the last and its neighbour both fit.
  assert.deepEqual(labelIndexes(11, 560), [0, 2, 4, 6, 8, 10]);
});

test("clampBrush: window stays inside the data, one run minimum", () => {
  assert.deepEqual(clampBrush(null, 30), [0, 29]);
  assert.deepEqual(clampBrush([0, 29], 30), [0, 29]);
  assert.deepEqual(clampBrush([-4, 99], 30), [0, 29]);
  assert.deepEqual(clampBrush([10, 5], 30), [10, 10]);
  assert.deepEqual(clampBrush([3.7, 8.2], 30), [3, 8]);
  assert.deepEqual(clampBrush([5, 9], 0), [0, 0]);
});

test("brush helpers: resize stops at the other handle, pan and jump keep span", () => {
  assert.deepEqual(brushResize([5, 10], "left", 8, 30), [8, 10]);
  assert.deepEqual(brushResize([5, 10], "left", 20, 30), [10, 10]);
  assert.deepEqual(brushResize([5, 10], "right", 2, 30), [5, 5]);
  assert.deepEqual(brushResize([5, 10], "right", 99, 30), [5, 29]);
  assert.deepEqual(brushPan([5, 10], 2, 15, 30), [13, 18]);
  assert.deepEqual(brushPan([5, 10], 0, -4, 30), [0, 5]);
  assert.deepEqual(brushPan([5, 10], 5, 40, 30), [24, 29]);
  assert.deepEqual(brushCentered([0, 5], 20, 30), [17, 22]);
  assert.deepEqual(brushCentered([10, 15], 1, 30), [0, 5]);
  assert.deepEqual(brushCentered([0, 29], 15, 30), [0, 29]);
});

test("brushResizeAt: edge follows the grab point, no first-move jump", () => {
  // Left edge at 5 grabbed at 5.4 (offset 0.4). A small move stays.
  assert.deepEqual(brushResizeAt([5, 10], "left", 0.4, 5.6, 30), [5, 10]);
  assert.deepEqual(brushResizeAt([5, 10], "left", 0.4, 4.4, 30), [4, 10]);
  // Grabbed just left of the edge at 4.8 (offset -0.2). Still no jump.
  assert.deepEqual(brushResizeAt([5, 10], "left", -0.2, 4.9, 30), [5, 10]);
  // Right edge exclusive end 11 grabbed at 10.7 (offset -0.3).
  assert.deepEqual(brushResizeAt([5, 10], "right", -0.3, 10.9, 30), [5, 10]);
  assert.deepEqual(brushResizeAt([5, 10], "right", -0.3, 11.8, 30), [5, 11]);
  // Handles still stop at each other.
  assert.deepEqual(brushResizeAt([5, 10], "left", 0, 20, 30), [10, 10]);
  assert.deepEqual(brushResizeAt([5, 10], "right", 0, 1, 30), [5, 5]);
});

test("gripPositions: both grips grabbable at any window width", () => {
  // Wide window: grips on their edges.
  assert.deepEqual(gripPositions(100, 80, 52, 400), [100, 170]);
  // 12px window: side by side, never overlapping.
  const [l, r] = gripPositions(100, 12, 52, 400);
  assert.ok(r >= l + 10);
  // Hard against either end: both grips stay inside the strip.
  const end = gripPositions(448, 4, 52, 400);
  assert.ok(end[0] >= 52 && end[1] + 10 <= 452 && end[1] >= end[0] + 10);
  const start = gripPositions(52, 4, 52, 400);
  assert.deepEqual(start, [52, 62]);
});

test("latestOnly: only the newest request token is current", () => {
  const guard = latestOnly();
  const a = guard.take();
  assert.equal(guard.isCurrent(a), true);
  const b = guard.take();
  // Out-of-order completion: B lands and applies, then A lands late
  // and must be dropped.
  assert.equal(guard.isCurrent(b), true);
  assert.equal(guard.isCurrent(a), false);
  const applied = [];
  if (guard.isCurrent(b)) applied.push("B");
  if (guard.isCurrent(a)) applied.push("A");
  assert.deepEqual(applied, ["B"]);
});

test("latestOnly: polls skip while a request runs, explicit requests win", () => {
  const guard = latestOnly();
  const poll = guard.take(true);
  assert.notEqual(poll, null);
  // A slow server doesn't lose every response to the next poll.
  assert.equal(guard.take(true), null);
  assert.equal(guard.isCurrent(poll), true);
  // Opening a run still goes out at once and supersedes the poll.
  const explicit = guard.take();
  assert.equal(guard.isCurrent(explicit), true);
  assert.equal(guard.take(true), null);
  guard.finish();
  assert.equal(guard.take(true), null);
  guard.finish();
  assert.notEqual(guard.take(true), null);
});

test("brushKey: arrows nudge one run, Home and End jump, handles never cross", () => {
  assert.deepEqual(brushKey([5, 10], "left", "ArrowLeft", 30), [4, 10]);
  assert.deepEqual(brushKey([5, 10], "left", "ArrowRight", 30), [6, 10]);
  assert.deepEqual(brushKey([5, 10], "right", "ArrowRight", 30), [5, 11]);
  assert.deepEqual(brushKey([5, 10], "left", "End", 30), [10, 10]);
  assert.deepEqual(brushKey([5, 10], "right", "Home", 30), [5, 5]);
  assert.deepEqual(brushKey([0, 10], "left", "ArrowLeft", 30), [0, 10]);
  assert.deepEqual(brushKey([5, 29], "right", "ArrowRight", 30), [5, 29]);
  assert.equal(brushKey([5, 10], "left", "Enter", 30), null);
});

test("brushWindow: holds on same ids and appends, resets on any other change", () => {
  const win = { sig: "a|b|c", range: [1, 2] };
  assert.deepEqual(brushWindow(win, "a|b|c"), [1, 2]);
  assert.deepEqual(brushWindow(win, "a|b|c|d"), [1, 2]);
  assert.equal(brushWindow(win, "a|b|cd"), null);
  assert.equal(brushWindow(win, "b|c|d"), null);
  assert.equal(brushWindow(win, "a|b"), null);
  assert.equal(brushWindow(null, "a|b|c"), null);
  assert.equal(brushWindow({ sig: "", range: [0, 0] }, "a"), null);
});

test("tipPosition: right of the point, flips left, clamps inside the box", () => {
  assert.deepEqual(tipPosition(100, 50, 120, 80, 600, 232), { left: 114, top: 38 });
  assert.deepEqual(tipPosition(550, 50, 120, 80, 600, 232), { left: 416, top: 38 });
  assert.deepEqual(tipPosition(60, 220, 120, 80, 150, 232), { left: 0, top: 152 });
  assert.deepEqual(tipPosition(10, 5, 120, 300, 600, 232), { left: 24, top: 0 });
});

test("chartKeyIndex: arrows step and stop at the ends, first press enters", () => {
  assert.equal(chartKeyIndex("ArrowRight", -1, 5), 0);
  assert.equal(chartKeyIndex("ArrowLeft", -1, 5), 4);
  assert.equal(chartKeyIndex("ArrowRight", 2, 5), 3);
  assert.equal(chartKeyIndex("ArrowRight", 4, 5), 4);
  assert.equal(chartKeyIndex("ArrowLeft", 0, 5), 0);
  assert.equal(chartKeyIndex("Home", 3, 5), 0);
  assert.equal(chartKeyIndex("End", 0, 5), 4);
  assert.equal(chartKeyIndex("Enter", 2, 5), null);
  assert.equal(chartKeyIndex("ArrowRight", -1, 0), null);
});

// --- Diagnose a slow run -------------------------------------------
// Events use the server shape (newest first). E() builds one event.
const E = (wire, input, cached, output) => ({
  "wire_ms": wire,
  "gen_ai.usage.input_tokens": input,
  "gen_ai.usage.cached_tokens": cached,
  "gen_ai.usage.output_tokens": output,
});

test("explainLines: all four lines from recorded data, model dominated", () => {
  // Newest first: call3, call2, call1.
  const events = [E(2000, 3000, 2500, 10), E(5000, 2000, 1000, 10), E(3000, 1000, 0, 10)];
  const lines = explainLines({ wall_ms: 12000, model_ms: 10000, provider: "meta", events });
  assert.equal(lines.length, 4);
  assert.match(lines[0], /Model time was 10\.0 s of 12\.0 s wall \(83%\)\. Model dominated\./);
  assert.match(lines[1], /Input tokens: 1,000 on call 1 → 3,000 on call 3 \(\+2,000\)\./);
  assert.match(lines[2], /Slowest call was #2 at 5\.0 s with 2,000 input tokens\./);
  assert.match(lines[3], /Cache covered 3,500 of 6,000 input tokens \(58%\)\./);
});

test("explainLines: overhead dominated wording", () => {
  const lines = explainLines({ wall_ms: 10000, model_ms: 2000, provider: "meta", events: [E(2000, 100, 0, 1)] });
  assert.match(lines[0], /Overhead dominated\./);
});

test("explainLines: each line appears only when its data exists", () => {
  // No wall/model: no share line.
  assert.deepEqual(explainLines({ wall_ms: null, model_ms: null, provider: "meta", events: [] }), []);
  // Single call: no growth line, but slowest + share still show.
  const single = explainLines({ wall_ms: 3000, model_ms: 3000, provider: "meta", events: [E(3000, 500, null, 5)] });
  assert.equal(single.length, 2);
  assert.ok(!single.some((l) => l.startsWith("Input tokens")));
  assert.ok(!single.some((l) => l.startsWith("Cache covered")));
  // Missing input on an end call: no growth line.
  const noInput = explainLines({ wall_ms: 8000, model_ms: 8000, provider: "meta", events: [E(4000, null, null, 1), E(4000, 100, null, 1)] });
  assert.ok(!noInput.some((l) => l.startsWith("Input tokens")));
  // No cache data at all: no cache line.
  const noCache = explainLines({ wall_ms: 8000, model_ms: 8000, provider: "meta", events: [E(4000, 200, null, 1), E(4000, 100, null, 1)] });
  assert.ok(!noCache.some((l) => l.startsWith("Cache")));
  // No per-call time: no slowest line.
  const noWire = explainLines({ wall_ms: 8000, model_ms: 5000, provider: "meta", events: [E(null, 200, 100, 1), E(null, 100, 50, 1)] });
  assert.ok(!noWire.some((l) => l.startsWith("Slowest")));
});

test("explainLines: cache share needs every call recorded", () => {
  // One call missing cached tokens: no cache line, never a share
  // over a partial denominator.
  const partialCache = explainLines({ wall_ms: 8000, model_ms: 8000, provider: "meta", events: [E(4000, 200, null, 1), E(4000, 100, 50, 1)] });
  assert.ok(!partialCache.some((l) => l.startsWith("Cache")));
  // One call missing input tokens: same rule.
  const partialInput = explainLines({ wall_ms: 8000, model_ms: 8000, provider: "meta", events: [E(4000, null, 10, 1), E(4000, 100, 50, 1)] });
  assert.ok(!partialInput.some((l) => l.startsWith("Cache")));
});

test("explainLines: Claude Code runs skip the slowest-call line", () => {
  const events = [E(null, 3000, 2500, null), E(null, 1000, 0, null)];
  const lines = explainLines({ wall_ms: 5000, model_ms: 4000, provider: "claude-code", events });
  assert.ok(!lines.some((l) => l.startsWith("Slowest")));
  // Share, growth and cache lines still come from recorded totals.
  assert.ok(lines.some((l) => l.startsWith("Model time was")));
  assert.ok(lines.some((l) => l.startsWith("Input tokens")));
  assert.ok(lines.some((l) => l.startsWith("Cache covered")));
  // Even if a wire value were present, Claude Code never shows slowest.
  const withWire = explainLines({ wall_ms: 5000, model_ms: 4000, provider: "claude-code", events: [E(9000, 100, 0, 1)] });
  assert.ok(!withWire.some((l) => l.startsWith("Slowest")));
});

test("usualBaseline: same prompt, provider and model, at least 3 earlier completed", () => {
  const sel = S({ run_id: "sel", at: "2026-01-10T00:00:00+00:00", prompt: "hi", provider: "meta", model: "m1", wall_ms: 18500 });
  const earlier = (id, at, wall) => S({ run_id: id, at, prompt: "hi", provider: "meta", model: "m1", wall_ms: wall, model_ms: wall - 100, overhead_ms: 100 });
  const sessions = [
    sel,
    earlier("e3", "2026-01-03T00:00:00+00:00", 14000),
    earlier("e2", "2026-01-02T00:00:00+00:00", 12000),
    earlier("e1", "2026-01-01T00:00:00+00:00", 10000),
  ];
  const base = usualBaseline(sel, sessions);
  assert.equal(base.count, 3);
  assert.equal(base.wall_ms, 12000);
  // Only 2 earlier runs: hidden.
  assert.equal(usualBaseline(sel, sessions.slice(0, 3)), null);
  // Different prompt never counts, even with 3 runs.
  const otherPrompt = sessions.map((s) => s.run_id === "sel" ? s : { ...s, prompt: "other" });
  assert.equal(usualBaseline(sel, otherPrompt), null);
  // Different provider or model never counts.
  const otherProvider = sessions.map((s) => s.run_id === "sel" ? s : { ...s, provider: "claude-code" });
  assert.equal(usualBaseline(sel, otherProvider), null);
  const otherModel = sessions.map((s) => s.run_id === "sel" ? s : { ...s, model: "other" });
  assert.equal(usualBaseline(sel, otherModel), null);
  // Failed/interrupted and later runs never count.
  const mixed = [
    sel,
    earlier("ok1", "2026-01-01T00:00:00+00:00", 10000),
    earlier("ok2", "2026-01-02T00:00:00+00:00", 10000),
    { ...earlier("bad", "2026-01-03T00:00:00+00:00", 10000), status: "failed" },
    earlier("later", "2026-01-20T00:00:00+00:00", 10000),
  ];
  assert.equal(usualBaseline(sel, mixed), null);
  // The selected run itself never counts.
  assert.equal(usualBaseline(sel, [sel, sel, sel, sel]), null);
  assert.equal(usualBaseline(null, sessions), null);
});

test("perCallSeries: oldest-first model time and input tokens, Muse only", () => {
  const events = [E(2000, 3000, 2500, 10), E(5000, 2000, 1000, 10), E(3000, 1000, 0, 10)];
  assert.deepEqual(perCallSeries(events, "meta"), [
    { call: 1, model_ms: 3000, input_tokens: 1000, cached_tokens: 0, output_tokens: 10, retries: 0, stalled_ms: null },
    { call: 2, model_ms: 5000, input_tokens: 2000, cached_tokens: 1000, output_tokens: 10, retries: 0, stalled_ms: null },
    { call: 3, model_ms: 2000, input_tokens: 3000, cached_tokens: 2500, output_tokens: 10, retries: 0, stalled_ms: null },
  ]);
  assert.deepEqual(perCallSeries(events, "claude-code"), []);
  assert.deepEqual(perCallSeries([], "meta"), []);
  // Missing values stay null, never 0.
  assert.deepEqual(perCallSeries([E(null, null, null, null)], "meta"),
    [{ call: 1, model_ms: null, input_tokens: null, cached_tokens: null, output_tokens: null, retries: 0, stalled_ms: null }]);
});

test("version filter: filterSessions and chips honour harness_version", () => {
  const rows = [
    S({ run_id: "a", harness_version: "Muse Code 1.4.13" }),
    S({ run_id: "b", harness_version: "2.1.310 (Claude Code)" }),
    S({ run_id: "c", harness_version: null }),
  ];
  const none = { q: "", provider: "", model: "", status: "", mode: "", version: "" };
  assert.equal(filterSessions(rows, none).length, 3);
  assert.deepEqual(filterSessions(rows, { ...none, version: "Muse Code 1.4.13" }).map((s) => s.run_id), ["a"]);
  assert.deepEqual(activeFilterChips({ provider: "", model: "", q: "", from: "", to: "", status: "", mode: "", version: "1.0" }).map((c) => c.key), ["version"]);
  const sorted = [rows[1], rows[2], rows[0]].sort((x, y) => compareSessions(x, y, "harness_version", "asc")).map((s) => s.run_id);
  assert.deepEqual(sorted, ["b", "a", "c"]);
});

test("explainLines: a near-even split is not called domination", () => {
  const lines = explainLines({ wall_ms: 18500, model_ms: 9400, provider: "meta", events: [] });
  assert.match(lines[0], /\(51%\)\. Model and overhead were about even\./);
});

test("explainLines: tool and approval lines only when the split has them", () => {
  const events = [E(3000, 1000, 0, 10)];
  const withSplit = explainLines({ wall_ms: 50000, model_ms: 10000, provider: "meta", events, split: { tool_ms: 41000, approval_ms: 126000, muse_ms: null } });
  assert.ok(withSplit.some((l) => l === "Tools ran for 41.0 s."));
  assert.ok(withSplit.some((l) => l.startsWith("Waited ")));
  const zero = explainLines({ wall_ms: 5000, model_ms: 5000, provider: "meta", events, split: { tool_ms: 0, approval_ms: 0, muse_ms: 0 } });
  assert.ok(!zero.some((l) => l.startsWith("Tools ran") || l.startsWith("Waited")));
  const missing = explainLines({ wall_ms: 5000, model_ms: 5000, provider: "meta", events, split: { tool_ms: null, approval_ms: null, muse_ms: null } });
  assert.ok(!missing.some((l) => l.startsWith("Tools ran") || l.startsWith("Waited")));
  const noSplit = explainLines({ wall_ms: 5000, model_ms: 5000, provider: "meta", events });
  assert.ok(!noSplit.some((l) => l.startsWith("Tools ran") || l.startsWith("Waited")));
});

test("explainLines + perCallSeries: retry shown only on the retried call", () => {
  // Newest first: call2 (clean), call1 (one retry, 5 s stalled).
  const events = [
    { ...E(3000, 110, 0, 11), retries: 0, stalled_ms: null },
    { ...E(11000, 100, 0, 10), retries: 1, stalled_ms: 5000 },
  ];
  const lines = explainLines({ wall_ms: 14000, model_ms: 14000, provider: "meta", events });
  assert.ok(lines.some((l) => l === "Call 1 retried once after the connection stalled for 5.0 s."));
  assert.ok(!lines.some((l) => l.startsWith("Call 2 retried")));
  const clean = explainLines({ wall_ms: 3000, model_ms: 3000, provider: "meta", events: [E(3000, 100, 0, 10)] });
  assert.ok(!clean.some((l) => l.includes("retried")));
  assert.deepEqual(perCallSeries(events, "meta").map((d) => [d.retries, d.stalled_ms]),
    [[1, 5000], [0, null]]);
  assert.equal(liveStateText({ state: "retrying connection", tool: null, attempt: "2/10" }),
    "Retrying connection (attempt 2/10)");
});

test("dataSignature: a running run changes signature as time and live state move", () => {
  const base = { selected: "r1", status: "running", sessions: [], events: [], timeline: [], reply: "", wall_ms: null, elapsed_ms: 1000, live_state: { state: "model call running", tool: null } };
  assert.equal(dataSignature(base), dataSignature({ ...base }));
  assert.notEqual(dataSignature(base), dataSignature({ ...base, elapsed_ms: 3000 }));
  assert.notEqual(dataSignature(base), dataSignature({ ...base, live_state: { state: "tool running", tool: "Bash" } }));
});

test("liveStateText: banner wording for every live state", () => {
  assert.equal(liveStateText(null), "");
  assert.equal(liveStateText({ state: "waiting for approval", tool: "Bash" }), "Waiting for approval: Bash");
  assert.equal(liveStateText({ state: "tool running", tool: "Read" }), "Tool running: Read");
  assert.equal(liveStateText({ state: "model call running", tool: null }), "Model call running");
  assert.equal(liveStateText({ state: "idle", tool: null }), "Idle");
  assert.equal(liveStateText({ state: "ended", tool: null }), "Ended");
});

test("no invented zeros: null model time stays null and medians skip it", () => {
  assert.equal(median([null, null]), null);
  assert.equal(median([null, 0, 10]), 5);
  assert.equal(median([0]), 0);
  const d = chartData([S({ run_id: "x", wall_ms: 900, model_ms: null, overhead_ms: null })], null);
  assert.equal(d[0].model_ms, null);
  // Wall minus nothing isn't overhead, so no bar and a dash.
  assert.equal(d[0].overhead_ms, null);
  assert.equal(d[0].overhead_s, 0);
  assert.equal(fmtSec(d[0].overhead_ms), "–");
  // Recorded overhead survives, even beside a missing model time.
  const kept = chartData([S({ wall_ms: 900, model_ms: null, overhead_ms: 100 })], null);
  assert.equal(kept[0].overhead_ms, 100);
  assert.equal(fmtSec(d[0].model_ms), "–");
  const zero = chartData([S({ run_id: "y", wall_ms: 900, model_ms: 0, overhead_ms: 900 })], null);
  assert.equal(zero[0].model_ms, 0);
});

test("fastestOf: a badge needs 3 runs per group and no overlap", () => {
  const leg = (key, walls) => ({ key, ...wallStats(walls.map((wall_ms) => ({ wall_ms }))) });
  const clear = fastestOf([leg("a", [90, 100, 110]), leg("b", [280, 300, 320]), { key: "c", wall: null }]);
  assert.deepEqual([...clear.fastestKeys], ["a"]);
  assert.equal(clear.fastRatio, 3);
  assert.equal(clear.note, null);
  // A lower median with too few runs is not evidence.
  const few = fastestOf([leg("a", [100]), leg("b", [300, 300, 300])]);
  assert.equal(few.fastestKeys.size, 0);
  assert.equal(few.note, "No fastest yet. Each provider/model needs 3 completed runs.");
  // a's slowest run (310) is slower than b's fastest (280).
  const overlap = fastestOf([leg("a", [90, 100, 310]), leg("b", [280, 300, 320])]);
  assert.equal(overlap.fastestKeys.size, 0);
  assert.equal(overlap.note, "No fastest. Wall times overlap between runs.");
  // Touching ranges and exact ties overlap too.
  assert.equal(fastestOf([leg("a", [100, 100, 100]), leg("b", [100, 100, 100])]).fastestKeys.size, 0);
  // Fewer than two groups with a wall time: nothing to compare, no note.
  const none = { fastestKeys: new Set(), fastRatio: null, note: null };
  assert.deepEqual(fastestOf([leg("a", [100, 100, 100])]), none);
  assert.deepEqual(fastestOf([]), none);
  assert.deepEqual(fastestOf([leg("a", [0, 0, 0]), leg("b", [100, 100, 100])]), none);
});

test("wallStats: median, count and range over recorded walls only", () => {
  assert.deepEqual(wallStats([{ wall_ms: 300 }, { wall_ms: null }, { wall_ms: 100 }, { wall_ms: 200 }]),
    { wall: 200, n: 3, min: 100, max: 300 });
  assert.deepEqual(wallStats([]), { wall: null, n: 0, min: null, max: null });
});

test("status constants: DID_NOT_COMPLETE is every known status that did not finish", () => {
  assert.deepEqual(DID_NOT_COMPLETE, ["failed", "interrupted", "timeout", "needs_approval", "unknown"]);
  assert.ok(STATUSES.includes("completed") && STATUSES.includes("running"));
  assert.ok(!DID_NOT_COMPLETE.includes("completed") && !DID_NOT_COMPLETE.includes("running"));
});

test("filterOptions: completed Meta models in use follow the known four", () => {
  const rows = [
    S({ provider: "meta", model: "crouton-alpha", status: "completed" }),
    S({ provider: "meta", model: "crouton-alpha", status: "failed" }),
    S({ provider: "meta", model: "muse-doesnotexist-9", status: "failed" }),
    S({ provider: "claude-code", model: "claude-sonnet-5-5", status: "completed" }),
    S({ provider: "meta", model: "muse-spark-1.3", status: "completed" }),
  ];
  assert.deepEqual(filterOptions(rows).models, [...META_MODELS, "crouton-alpha"]);
});

test("filterOptions: providers from data, only Meta models listed", () => {
  const rows = [
    S({ provider: "meta", model: "muse-wonder-1.0" }),
    S({ provider: "claude-code", model: "claude-sonnet-5-5" }),
    S({ provider: "meta", model: "muse-wonder-1.0" }),
    S({ provider: null, model: null }),
  ];
  assert.deepEqual(filterOptions(rows), { providers: ["claude-code", "meta"], models: [...META_MODELS] });
  assert.deepEqual(filterOptions([]), { providers: [], models: [...META_MODELS] });
  assert.deepEqual(META_MODELS, ["muse-wonder-1.0", "muse-wonder-full-1.0",
    "muse-spark-1.3", "muse-spark-1.2"]);
});

test("usualBaseline: never compares across context modes", () => {
  const base = { prompt: "p", provider: "meta", model: "m", status: "completed", wall_ms: 1000 };
  const earlier = [1, 2, 3].map((i) => ({ ...base, run_id: "e" + i, at: "2026-01-0" + i, context_mode: "full" }));
  const sel = { ...base, run_id: "sel", at: "2026-01-09", context_mode: "minimal" };
  assert.equal(usualBaseline(sel, earlier), null);
  assert.equal(usualBaseline({ ...sel, context_mode: "full" }, earlier).count, 3);
});

const T = (at, operation, wire_ms = null, duration_ms = null) => ({ at, operation, wire_ms, duration_ms });

const REPLAY_TIMELINE = [
  T("2026-01-01T00:00:00.000Z", "runtime.user_intent.accepted accepted"),
  T("2026-01-01T00:00:05.000Z", "runtime.session model_completed", 4000, 100),
  T(null, "system init"),
  T("2026-01-01T00:00:08.000Z", "tool_batch.effect.started tool_batch_effect"),
  T("2026-01-01T00:00:10.000Z", "runtime.session model_completed", 1500, 0),
];

// Newest first, as the server sends events. Call 1 retried and stalled.
const REPLAY_EVENTS = [
  { ...E(1500, 200, 50, 20), retries: 0, stalled_ms: null },
  { ...E(4000, 100, 0, 10), retries: 1, stalled_ms: 3000 },
];

test("replayLabel: friendly names for known steps, raw text otherwise", () => {
  assert.equal(replayLabel("runtime.session model_completed"), "Model call landed");
  assert.equal(replayLabel("runtime.user_intent.accepted accepted"), "Prompt accepted");
  assert.equal(replayLabel("tool_batch.effect.started tool_batch_effect"), "Tool started");
  assert.equal(replayLabel("tool_batch.effect.terminal tool_batch_effect"), "Tool finished");
  assert.equal(replayLabel("approval_wait.effect.started x"), "Approval wait started");
  assert.equal(replayLabel("approval_wait.effect.terminal x"), "Approval wait ended");
  assert.equal(replayLabel("weird new thing"), "weird new thing");
  assert.equal(replayLabel(null), "–");
});

test("replaySeries: timed points get real offsets, untimed rows stay off the ruler", () => {
  const s = replaySeries(REPLAY_TIMELINE, REPLAY_EVENTS);
  assert.equal(s.span_ms, 10000);
  assert.deepEqual(s.points.map((p) => p.offset_ms), [0, 5000, 8000, 10000]);
  assert.deepEqual(s.points.map((p) => p.kind), ["step", "model", "tool", "model"]);
  assert.equal(s.untimed.length, 1);
  assert.equal(s.untimed[0].operation, "system init");
  // A model bar start is its landing time minus its recorded model time.
  assert.equal(s.points[1].model_start_ms, 1000);
  assert.equal(s.points[3].model_start_ms, 8500);
  assert.equal(s.points[0].model_start_ms, null);
  // Landings pair model rows with calls in order, retry fields included.
  assert.deepEqual(s.landings.map((l) => [l.call, l.offset_ms, l.input_tokens, l.retries, l.stalled_ms]),
    [[1, 5000, 100, 1, 3000], [2, 10000, 200, 0, null]]);
  assert.deepEqual(replaySeries([], []), { points: [], untimed: [], landings: [], span_ms: 0, start_at: null, end_at: null });
  assert.deepEqual(replaySeries(null, null).points, []);
});

test("replayAt: counters only count calls that had landed by then", () => {
  const s = replaySeries(REPLAY_TIMELINE, REPLAY_EVENTS);
  const before = replayAt(s, 2000);
  assert.equal(before.calls_landed, 0);
  assert.equal(before.input_tokens, null);
  assert.equal(before.model_ms, null);
  assert.equal(before.in_flight_call, 1);
  assert.equal(before.current.label, "Prompt accepted");
  assert.equal(before.next.offset_ms, 5000);
  const mid = replayAt(s, 5000);
  assert.equal(mid.calls_landed, 1);
  assert.equal(mid.input_tokens, 100);
  assert.equal(mid.output_tokens, 10);
  assert.equal(mid.model_ms, 4000);
  assert.equal(mid.in_flight_call, null);
  const end = replayAt(s, 999999);
  assert.equal(end.offset_ms, 10000);
  assert.equal(end.calls_landed, 2);
  assert.equal(end.input_tokens, 300);
  assert.equal(end.model_ms, 5500);
  assert.equal(end.next, null);
  // A landed call with a missing value makes that total a dash, not a part sum.
  const missing = replaySeries(REPLAY_TIMELINE, [
    { ...E(1500, 200, 50, 20), retries: 0, stalled_ms: null },
    { ...E(null, null, null, null), retries: 0, stalled_ms: null },
  ]);
  assert.equal(replayAt(missing, 10000).input_tokens, null);
  assert.equal(replayAt(missing, 10000).calls_landed, 2);
});

test("replayPair: shared span, merged offsets, recorded start gap", () => {
  const a = replaySeries(REPLAY_TIMELINE, REPLAY_EVENTS);
  const b = replaySeries([
    T("2026-01-01T00:00:02.000Z", "runtime.user_intent.accepted accepted"),
    T("2026-01-01T00:00:07.000Z", "runtime.session model_completed", 3000, 0),
    T("2026-01-01T00:00:07.000Z", "runtime.session capture"),
    T("2026-01-01T00:00:20.000Z", "runtime.session model_completed", 2000, 0),
  ], []);
  const pair = replayPair(a, b);
  assert.equal(pair.span_ms, 18000);
  assert.deepEqual(pair.offsets, [0, 5000, 8000, 10000, 18000]);
  assert.equal(pair.gap_ms, 2000);
  assert.equal(replayPair(b, a).gap_ms, -2000);
  // Missing starts give a null gap, never a made-up zero.
  assert.equal(replayPair(a, replaySeries([], [])).gap_ms, null);
  assert.equal(replayPair(a, replaySeries([], [])).span_ms, 10000);
  assert.deepEqual(replayPair(null, null), { span_ms: 0, offsets: [], gap_ms: null });
  assert.deepEqual(replayPair(undefined, a).offsets, [0, 5000, 8000, 10000]);
});

test("replaySeries: no timed model rows means no landings, steps still replay", () => {
  const tl = [
    T(null, "system init", null, 2745),
    T("2026-01-01T00:00:03.000Z", "assistant", null, 421),
    T("2026-01-01T00:00:04.000Z", "user", null, 1212),
  ];
  const s = replaySeries(tl, [E(null, 1632, 0, null)]);
  assert.deepEqual(s.points.map((p) => p.offset_ms), [0, 1000]);
  assert.deepEqual(s.landings, []);
  assert.equal(replayAt(s, 1000).input_tokens, null);
});

const LANE = (lane, bytes, wire = "w", lane_count = 1) => ({ lane, source: "s", wire, bytes, lane_count });
const TRACE = (step, total, user, lanes, og = 0, ob = 0) => ({
  step, total_bytes: total, user_bytes: user, omitted_groups: og, omitted_bytes: ob, lanes,
});
const XRAY = [
  TRACE(0, 1000, 10, [LANE("system_base", 600), LANE("context", 390), LANE("history", 10), LANE("provider_options", 0, "option:a"), LANE("provider_options", 0, "option:b")]),
  TRACE(1, 1250, 10, [LANE("system_base", 600), LANE("context", 390), LANE("history", 200, "w", 3), LANE("tool_result", 10)], 1, 50),
];

test("xrayLaneName: friendly names, raw fallback, dash for missing", () => {
  assert.equal(xrayLaneName("system_base"), "System prompt");
  assert.equal(xrayLaneName("history"), "Conversation so far");
  assert.equal(xrayLaneName("future_lane"), "future_lane");
  assert.equal(xrayLaneName(null), "–");
});

test("xraySeries: lanes group by name, zero groups counted, widths in bytes", () => {
  const s = xraySeries(XRAY);
  assert.deepEqual(s.steps.map((t) => t.total_bytes), [1000, 1250]);
  assert.deepEqual(s.laneOrder, ["system_base", "context", "history", "tool_result"]);
  // Duplicate provider_options groups merge into one zero lane, kept out
  // of the bars but counted as raw zero groups.
  assert.equal(s.steps[0].zero_groups, 2);
  assert.ok(!s.steps[0].lanes.some((l) => l.lane === "provider_options"));
  assert.deepEqual(s.steps[0].lanes.map((l) => [l.lane, l.bytes]),
    [["system_base", 600], ["context", 390], ["history", 10]]);
  assert.equal(s.steps[1].partial, true);
  assert.equal(s.steps[0].partial, false);
  // A lane with bytes in one step and none recorded in another is null
  // there, so the table can show a dash instead of an invented 0.
  assert.equal(s.steps[0].byLane.tool_result, null);
  assert.equal(s.steps[1].byLane.tool_result, 10);
  assert.deepEqual(xraySeries([]), { steps: [], laneOrder: [] });
  assert.deepEqual(xraySeries(null).steps, []);
});

test("xrayHeadline and xrayLines: first-call story from recorded bytes only", () => {
  const s = xraySeries(XRAY);
  const head = xrayHeadline(s);
  assert.equal(head.total_bytes, 1000);
  assert.equal(head.user_bytes, 10);
  assert.equal(head.user_pct, 1);
  const lines = xrayLines(s);
  assert.ok(lines.some((l) => l === "Request size grew from 1,000 to 1,250 bytes across 2 calls (+250 bytes)."));
  assert.ok(lines.some((l) => l === "Conversation so far grew from 10 to 200 bytes."));
  assert.ok(lines.some((l) => l === "System prompt held at 600 bytes on every call."));
  assert.ok(lines.some((l) => l.includes("partial")));
  // Nothing recorded, nothing said.
  assert.equal(xrayHeadline(xraySeries([])), null);
  assert.deepEqual(xrayLines(xraySeries([])), []);
  const missing = xrayHeadline(xraySeries([TRACE(0, null, null, [])]));
  assert.deepEqual(missing, { total_bytes: null, user_bytes: null, user_pct: null });
});

const VA = "Muse Code 1.4.13 (fake-a)";
const VB = "Muse Code 1.4.14 (fake-b)";
const RS = (over) => ({
  suite_prompt: "sky", prompt: "why blue", provider: "meta", model: "m1",
  context_mode: "minimal", harness_version: VA, status: "completed",
  at: "2026-01-01T00:00:00Z", wall_ms: 200, model_ms: 80,
  input_tokens: 1000, ...over,
});
const RADAR_ROWS = [
  RS({ run_id: "1", wall_ms: 100 }),
  RS({ run_id: "2", wall_ms: 300, at: "2026-01-02T00:00:00Z" }),
  RS({ run_id: "3", wall_ms: 200, at: "2026-01-03T00:00:00Z" }),
  RS({ run_id: "4", wall_ms: 400, harness_version: VB, at: "2026-02-01T00:00:00Z" }),
  RS({ run_id: "5", wall_ms: 600, harness_version: VB, at: "2026-02-02T00:00:00Z" }),
  RS({ run_id: "5b", wall_ms: 500, harness_version: VB, at: "2026-02-02T12:00:00Z" }),
  RS({ run_id: "6", wall_ms: 99999, status: "failed", harness_version: VB, at: "2026-02-03T00:00:00Z" }),
  RS({ run_id: "7", suite_prompt: null, prompt: "loose prompt", harness_version: null }),
];

test("radarMatrix: version columns, medians, threshold delta", () => {
  const m = radarMatrix(RADAR_ROWS);
  assert.deepEqual(m.versions.map((v) => v.label), ["Version not recorded", VA, VB]);
  const sky = m.rows[0];
  assert.equal(sky.label, "sky");
  assert.equal(sky.suite, true);
  assert.equal(sky.cells[VA].n, 3);
  assert.equal(sky.cells[VA].wall_ms, 200);
  // The failed run never feeds a median or a count.
  assert.equal(sky.cells[VB].n, 3);
  assert.equal(sky.cells[VB].wall_ms, 500);
  assert.equal(sky.delta.from_version, VA);
  assert.equal(sky.delta.to_version, VB);
  assert.deepEqual(sky.delta.wall_ms, { from: 200, to: 500, diff: 300, pct: 150 });
  const loose = m.rows.find((r) => r.label === "loose prompt");
  assert.equal(loose.suite, false);
  assert.equal(loose.delta, null);
  assert.deepEqual(radarMatrix([]), { versions: [], rows: [] });
});

test("radarMatrix: an unstamped run with the same prompt joins the suite group", () => {
  const rows = [
    RS({ run_id: "s1" }),
    // Same prompt, provider, model and context, recorded before the
    // suite existed. It belongs to the same held-constant group.
    RS({ run_id: "old", suite_prompt: null, wall_ms: 260 }),
    RS({ run_id: "diff", suite_prompt: null, context_mode: "full" }),
  ];
  const m = radarMatrix(rows);
  assert.equal(m.rows.length, 2);
  const sky = m.rows.find((r) => r.label === "sky");
  assert.equal(sky.suite, true);
  assert.equal(sky.cells[VA].n, 2);
  assert.equal(sky.cells[VA].wall_ms, 230);
});

test("radarMatrix: a version with two runs earns no delta", () => {
  const rows = RADAR_ROWS.filter((r) => r.run_id !== "5");
  const sky = radarMatrix(rows).rows[0];
  assert.equal(sky.cells[VB].n, 2);
  assert.equal(sky.delta, null);
});

test("radarReport: mechanical summary and method, recorded numbers only", () => {
  const text = radarReport(radarMatrix(RADAR_ROWS), "2026-03-04T10:00:00Z");
  assert.match(text, /^# Muse latency report/m);
  assert.match(text, /Date: 2026-03-04/);
  assert.match(text, /Reporter: \(fill in\)/);
  assert.match(text, /sky: median wall 200 ms -> 500 ms \(\+150%\)/);
  assert.match(text, /Nothing is estimated/);
  assert.match(text, /Not held constant: machine load, network/);
  // Token medians display rounded. Half a token is maths, not a count.
  const halves = radarReport(radarMatrix([
    RS({ run_id: "h1", input_tokens: 1000 }),
    RS({ run_id: "h2", input_tokens: 1001 }),
  ]), "2026-03-04T10:00:00Z");
  assert.ok(!halves.includes("1,000.5"));
  assert.match(halves, /1,001/);
  const empty = radarReport(radarMatrix([]), "2026-03-04T10:00:00Z");
  assert.match(empty, /No prompt has two versions/);
  assert.match(empty, /Run meta-benchmark --suite under a second version/);
  assert.ok(!empty.includes("./run-muse"));
});

test("xrayFirstLanes: biggest recorded lanes first, works without a system lane", () => {
  assert.deepEqual(xrayFirstLanes(xraySeries(XRAY), 2).map((l) => l.lane),
    ["system_base", "context"]);
  // Echo-style trace: no system_base recorded at all.
  const echo = xraySeries([TRACE(0, 39327, 9, [LANE("context", 39318), LANE("history", 9)])]);
  assert.deepEqual(xrayFirstLanes(echo, 2).map((l) => [l.lane, l.bytes]),
    [["context", 39318], ["history", 9]]);
  assert.deepEqual(xrayFirstLanes(xraySeries([]), 2), []);
});

const DIAG_TL = [
  T("2026-01-01T00:00:00.000Z", "runtime.user_intent.accepted accepted"),
  T("2026-01-01T00:03:10.000Z", "runtime.session model_completed", 188550),
];
const DIAG = (over) => ({
  wall_ms: 192586, model_ms: 188550, provider: "meta",
  events: [{ ...E(188550, 29037, 0, 25), retries: 1, stalled_ms: 181140 }],
  split: { model_ms: 188550, tool_ms: 0, approval_ms: 0, muse_ms: 4036 },
  timeline: DIAG_TL, baseline: null, ...over,
});

test("diagnoseRun: stall run reads as buckets then stall finding", () => {
  const d = diagnoseRun(DIAG());
  assert.equal(d.buckets[0].key, "model");
  assert.equal(d.buckets[0].share_pct, 98);
  assert.match(d.verdict, /Most of this run was model time \(98% of wall\)\./);
  assert.equal(d.findings[0].kind, "stalled");
  assert.match(d.findings[0].text, /94% of wall, inside model time/);
  assert.equal(d.findings[0].call, 1);
  assert.equal(d.findings[0].replay_offset_ms, 190000);
  // The fixed context finding follows. One call means no cache story.
  assert.ok(d.findings.some((f) => f.kind === "fixed-context"));
  assert.ok(!d.findings.some((f) => f.kind === "weak-cache"));
  assert.ok(!d.findings.some((f) => f.kind === "dominant-call"));
});

test("diagnoseRun: thresholds fire and stay silent on both sides", () => {
  const grow = (inputs) => diagnoseRun({
    wall_ms: 100000, model_ms: 90000, provider: "meta",
    events: inputs.map((n) => E(1000, n, 0, 10)).reverse(),
    split: { model_ms: 90000, tool_ms: 0, approval_ms: 0, muse_ms: 10000 },
    timeline: [], baseline: null,
  }).findings.some((f) => f.kind === "context-growth");
  assert.equal(grow([4000, 6000, 10000]), true);
  assert.equal(grow([4000, 6000, 7600]), false);
  const dom = (wires) => diagnoseRun({
    wall_ms: 100000, model_ms: wires.reduce((a, b) => a + b, 0), provider: "meta",
    events: wires.map((w) => E(w, 100, 0, 10)).reverse(),
    split: { model_ms: wires.reduce((a, b) => a + b, 0), tool_ms: 0, approval_ms: 0, muse_ms: 0 },
    timeline: [], baseline: null,
  }).findings.some((f) => f.kind === "dominant-call");
  assert.equal(dom([60000, 20000, 20000]), true);
  assert.equal(dom([60000, 40000]), false);
  // One missing wire time: no dominant-call share, never a partial one.
  assert.equal(dom([60000, 20000, null]), false);
  const usual = (wall, base) => diagnoseRun({
    wall_ms: wall, model_ms: wall, provider: "meta",
    events: [E(wall, 100, 0, 10)],
    split: { model_ms: wall, tool_ms: 0, approval_ms: 0, muse_ms: 0 },
    timeline: [], baseline: base ? { wall_ms: base, count: 4 } : null,
  }).findings.some((f) => f.kind === "slower-than-usual");
  assert.equal(usual(40000, 30000), true);
  assert.equal(usual(33000, 30000), false);
  assert.equal(usual(40000, null), false);
});

test("diagnoseRun: recorded-ms findings rank biggest first, cap holds", () => {
  const d = diagnoseRun(DIAG({
    wall_ms: 100000, model_ms: 40000,
    split: { model_ms: 40000, tool_ms: 5000, approval_ms: 30000, muse_ms: 25000 },
    events: [{ ...E(40000, 29037, 0, 25), retries: 1, stalled_ms: 10000 }],
  }));
  const kinds = d.findings.map((f) => f.kind);
  assert.ok(kinds.indexOf("approval") < kinds.indexOf("muse-overhead"));
  assert.ok(kinds.indexOf("muse-overhead") < kinds.indexOf("stalled"));
  assert.ok(d.findings.length <= 6);
});

test("diagnoseRun: Claude Code runs thin out without invented call detail", () => {
  const d = diagnoseRun({
    wall_ms: 40000, model_ms: 38000, provider: "claude-code",
    events: [{ ...E(null, 1500, 0, null), retries: 0, stalled_ms: null }],
    split: { model_ms: 38000, tool_ms: null, approval_ms: null, muse_ms: null },
    timeline: [], baseline: null,
  });
  assert.equal(d.buckets[0].key, "model");
  assert.deepEqual(d.findings, []);
  assert.deepEqual(diagnoseRun({}).findings, []);
  assert.equal(diagnoseRun({}).verdict, null);
});

const IV = (kind, name, start, dur, wait = 0) => ({
  kind, name,
  start_at: "2026-01-01T00:00:" + String(start).padStart(2, "0") + ".000Z",
  end_at: "2026-01-01T00:00:" + String(start + Math.round(dur / 1000)).padStart(2, "0") + ".000Z",
  duration_ms: dur, wait_ms: wait,
});
const TOOLS = {
  intervals: [
    IV("tool", "bash", 5, 20000, 12000),
    IV("tool", "bash", 30, 21000, 0),
    IV("tool", "read_file", 55, 500),
    IV("approval", "bash", 6, 12000),
  ],
  unclosed_tools: [], unclosed_approvals: [],
};

test("toolTotals: groups by recorded name, slowest single kept", () => {
  const totals = toolTotals(TOOLS);
  assert.equal(totals[0].name, "bash");
  assert.equal(totals[0].total_ms, 41000);
  assert.equal(totals[0].calls, 2);
  assert.equal(totals[0].wait_ms, 12000);
  assert.equal(totals[0].slowest_ms, 21000);
  assert.deepEqual(toolTotals(null), []);
  assert.deepEqual(toolTotals({ intervals: [] }), []);
});

test("diagnoseRun: slowest tool named over threshold, silent under it", () => {
  const base = {
    wall_ms: 100000, model_ms: 50000, provider: "meta",
    events: [E(50000, 1000, 0, 10)],
    split: { model_ms: 50000, tool_ms: 29000, approval_ms: 12000, muse_ms: 9000 },
    timeline: DIAG_TL, baseline: null,
  };
  const d = diagnoseRun({ ...base, intervals: TOOLS });
  const tool = d.findings.find((f) => f.kind === "slowest-tool");
  assert.ok(tool);
  assert.match(tool.text, /^bash took /);
  assert.match(tool.text, /across 2 calls \(41% of wall\)/);
  assert.match(tool.text, /Approval wait inside those calls adds up to/);
  // Evidence starts at the slowest single call, 30 s after step one.
  assert.equal(tool.replay_offset_ms, 30000);
  // The approval finding names its tool now that intervals carry it.
  const appr = d.findings.find((f) => f.kind === "approval");
  assert.match(appr.text, /^Approval wait for bash took /);
  const quiet = diagnoseRun({ ...base, intervals: {
    intervals: [IV("tool", "bash", 5, 900)], unclosed_tools: [], unclosed_approvals: [],
  } });
  assert.ok(!quiet.findings.some((f) => f.kind === "slowest-tool"));
});

test("diagnoseRun: unclosed intervals become a partial note, never a finding", () => {
  const d = diagnoseRun({ ...DIAG(), intervals: {
    intervals: [], unclosed_tools: ["bash"], unclosed_approvals: [],
  } });
  assert.match(d.partial_note, /bash started but never recorded a finish/);
  assert.equal(diagnoseRun(DIAG()).partial_note, null);
});

test("parseReplayStart: numeric offsets clamp, junk becomes zero", () => {
  assert.equal(parseReplayStart("5000", 10000), 5000);
  assert.equal(parseReplayStart("99999", 10000), 10000);
  assert.equal(parseReplayStart("-5", 10000), 0);
  assert.equal(parseReplayStart("abc", 10000), 0);
  assert.equal(parseReplayStart(null, 10000), 0);
  assert.equal(parseReplayStart("5000", 0), 0);
});

// --- Shareable run cards and repro packs -----------------------------
// PAYLOAD mimics the /api/logs shape for the stall run. Events are
// newest first, exactly as the server sends them.

const PAYLOAD = (over) => ({
  selected: "20261025-100503-bc9687",
  sessions: [{
    run_id: "20261025-100503-bc9687", at: "2026-10-25T14:05:03+00:00",
    prompt: "what is 2+2", provider: "meta", model: "muse-wonder-full-1.0",
    context_mode: "full", harness_version: "Muse Code 1.4.13 (1.4.13-R6996.1)",
    status: "completed", calls: 1, wall_ms: 192586, model_ms: 188550,
    input_tokens: 29037, output_tokens: 25,
  }],
  prompt: "what is 2+2", reply: "REPLY-TEXT-HERE", provider: "meta",
  model: "muse-wonder-full-1.0",
  harness_version: "Muse Code 1.4.13 (1.4.13-R6996.1)",
  status: "completed", wall_ms: 192586, model_ms: 188550,
  time_split: { model_ms: 188550, tool_ms: 0, approval_ms: 0, muse_ms: 4036 },
  events: [{ ...E(188550, 29037, 0, 25), model: "muse-wonder-full-1.0", retries: 1, stalled_ms: 181140 }],
  timeline: DIAG_TL, errors: [], xray: [],
  intervals: { intervals: [], unclosed_tools: [], unclosed_approvals: [] },
  ...over,
});

test("runCard: stall run carries identity, verdict and stall finding", () => {
  const card = runCard(PAYLOAD());
  assert.match(card, /^# Run card: 20261025-100503-bc9687/m);
  assert.match(card, /meta\/muse-wonder-full-1\.0/);
  assert.match(card, /Status: completed/);
  assert.match(card, /Most of this run was model time \(98% of wall\)\./);
  assert.match(card, /94% of wall, inside model time/);
  assert.match(card, /Input tokens: 29,037/);
  assert.match(card, /Recorded data only/);
});

test("runCard: reply stays off the card and no path or command leaks", () => {
  const card = runCard(PAYLOAD());
  assert.ok(!card.includes("REPLY-TEXT-HERE"));
  assert.ok(!card.includes("/Users/"));
  assert.ok(!card.includes("muse exec"));
});

test("runCard: long prompt truncates on the card with a plain note", () => {
  const long = "x".repeat(500);
  const card = runCard(PAYLOAD({ prompt: long }));
  assert.ok(!card.includes(long));
  assert.match(card, /truncated/);
  assert.ok(card.includes("x".repeat(100)));
});

test("runCard: fence-hostile prompt cannot break out of its fence", () => {
  const card = runCard(PAYLOAD({ prompt: "# not a heading\n```\nboom" }));
  assert.ok(card.includes("````"));
  const lines = card.split("\n");
  const at = lines.indexOf("# not a heading");
  assert.ok(at > 0 && lines[at - 1].startsWith("````"));
});

test("runCard: no-events run shows dashes and plain words, no verdict", () => {
  const card = runCard(PAYLOAD({
    events: [], wall_ms: null, model_ms: null, time_split: {},
    sessions: [{ run_id: "20261025-100503-bc9687", at: "2026-10-25T14:05:03+00:00", prompt: "what is 2+2", provider: "meta", model: "m1", status: "failed", calls: 0 }],
  }));
  assert.match(card, /No calls were recorded/);
  assert.ok(card.includes("–"));
  assert.ok(!card.includes("Most of this run"));
});

test("runCard: running run says so and skips diagnosis", () => {
  const card = runCard(PAYLOAD({ status: "running" }));
  assert.match(card, /Run in progress/);
  assert.ok(!card.includes("Most of this run"));
});

test("runCard: empty payload degrades to plain words, never crashes", () => {
  assert.match(runCard({}), /No run selected/);
  assert.match(runCard(null), /No run selected/);
});

test("runCard: usual baseline line appears with 3 earlier matches", () => {
  const earlier = [1, 2, 3].map((n) => ({
    run_id: "earlier-" + n, at: "2026-10-24T14:05:03+00:00",
    prompt: "what is 2+2", provider: "meta", model: "muse-wonder-full-1.0",
    context_mode: "full", status: "completed", calls: 1,
    wall_ms: 8000, model_ms: 7000, overhead_ms: 1000,
    input_tokens: 29000, output_tokens: 20,
  }));
  const base = PAYLOAD();
  const card = runCard({ ...base, sessions: [...base.sessions, ...earlier] });
  assert.match(card, /usual 8\.0 s/);
});

test("selectedRunFacts: matches the inputs Overview assembles by hand", () => {
  const f = selectedRunFacts(PAYLOAD());
  assert.equal(f.sel.run_id, "20261025-100503-bc9687");
  assert.equal(f.wall, 192586);
  assert.equal(f.modelTotal, 188550);
  assert.equal(f.hasEvents, true);
  assert.equal(f.isRunning, false);
  assert.match(f.diag.verdict, /98% of wall/);
  assert.equal(selectedRunFacts(PAYLOAD({ status: "running" })).diag, null);
  assert.equal(selectedRunFacts({}).hasEvents, false);
  assert.equal(selectedRunFacts({}).wall, null);
});

test("selectedRunFacts: overlapping calls never fall back to summed call time", () => {
  const base = PAYLOAD();
  assert.ok(selectedRunFacts(base).modelTotal != null);
  const f = selectedRunFacts({ ...base, model_ms: null, model_note: "overlap" });
  assert.equal(f.modelTotal, null);
});

test("selectedRunFacts: a run with no calls keeps its recorded wall", () => {
  const sessions = [{ run_id: "r1", status: "completed", wall_ms: 2526 }];
  const f = selectedRunFacts({ selected: "r1", sessions, events: [], wall_ms: 2526 });
  assert.equal(f.wall, 2526);
  assert.equal(f.modelTotal, null);
  const live = [{ run_id: "r2", status: "running", wall_ms: null }];
  assert.equal(selectedRunFacts({ selected: "r2", sessions: live, events: [], wall_ms: 900 }).wall, null);
});

test("selectedRunFacts: sums need every call, never a partial total", () => {
  const events = [
    { ...E(2000, 500, 0, 5), retries: 0, stalled_ms: null },
    { ...E(1000, 300, 0, 3), retries: 1, stalled_ms: 400 },
  ];
  const whole = selectedRunFacts(PAYLOAD({ model_ms: null, events }));
  assert.equal(whole.modelTotal, 3000);
  assert.equal(whole.retryTotal, 1);
  // A clean call has no stall to add, so 400 is complete.
  assert.equal(whole.stalledTotal, 400);
  const noWire = selectedRunFacts(PAYLOAD({ model_ms: null,
    events: [{ ...events[0], wire_ms: null }, events[1]] }));
  assert.equal(noWire.modelTotal, null);
  const noRetries = selectedRunFacts(PAYLOAD({
    events: [{ ...events[0], retries: null }, events[1]] }));
  assert.equal(noRetries.retryTotal, null);
  assert.equal(noRetries.stalledTotal, null);
  const noStall = selectedRunFacts(PAYLOAD({
    events: [events[0], { ...events[1], stalled_ms: null }] }));
  assert.equal(noStall.retryTotal, 1);
  assert.equal(noStall.stalledTotal, null);
  assert.equal(selectedRunFacts({}).retryTotal, null);
  // The server's own model total still wins when it sent one.
  assert.equal(selectedRunFacts(PAYLOAD({ events: [{ ...events[0], wire_ms: null }] })).modelTotal, 188550);
});

test("reproPack: embeds the card body, full prompt and full reply", () => {
  const pack = reproPack(PAYLOAD());
  assert.match(pack, /^# Repro pack: 20261025-100503-bc9687/m);
  assert.match(pack, /## Run card/);
  assert.match(pack, /Most of this run was model time \(98% of wall\)\./);
  assert.match(pack, /## Prompt in full/);
  assert.match(pack, /## Reply/);
  assert.ok(pack.includes("REPLY-TEXT-HERE"));
  const long = "y".repeat(500);
  assert.ok(reproPack(PAYLOAD({ prompt: long })).includes(long));
});

test("reproPack: rerun command rebuilt from recorded fields only", () => {
  const pack = reproPack(PAYLOAD());
  assert.ok(pack.includes('meta-benchmark --provider "meta" --model "muse-wonder-full-1.0" "what is 2+2"'));
  assert.ok(!pack.includes("./run-muse"));
  assert.ok(!pack.includes("--minimal"));
  assert.ok(!pack.includes("/Users/"));
  assert.ok(!pack.includes("muse exec"));
  const base = PAYLOAD();
  const minimal = reproPack({
    ...base,
    sessions: [{ ...base.sessions[0], context_mode: "minimal" }],
  });
  assert.ok(minimal.includes("--minimal"));
  const quoted = reproPack(PAYLOAD({ prompt: 'say "hi" and pay $5' }));
  assert.ok(quoted.includes('\\"hi\\"'));
  assert.ok(quoted.includes("\\$5"));
  const watched = reproPack({
    ...base,
    sessions: [{ ...base.sessions[0], context_mode: "interactive" }],
  });
  // Hostile provider and model stay inside their quotes.
  const hostile = reproPack(PAYLOAD({ provider: "meta; rm -rf ~ #", model: 'm $(id) "x"' }));
  assert.ok(hostile.includes('--provider "meta; rm -rf ~ #"'));
  assert.ok(hostile.includes('--model "m \\$(id) \\"x\\""'));
  assert.match(watched, /interactive session/);
  assert.ok(!watched.includes("meta-benchmark --provider"));
});

test("reproPack: per-call table is chronological with dash discipline", () => {
  const pack = reproPack(PAYLOAD());
  assert.match(pack, /\| Call \| Model \| Model time \| Input \| Output \| Cached \| Reasoning \| Retries \| Stalled \|/);
  assert.match(pack, /\| 1 \| muse-wonder-full-1\.0 \| 3m 8\.6 s \| 29,037 \| 25 \| 0 \| – \| 1 \| 3m 1\.1 s \|/);
  const two = reproPack(PAYLOAD({
    events: [
      { ...E(2000, 500, 0, 5), model: "m1", retries: 0, stalled_ms: null },
      { ...E(1000, 300, 0, 3), model: "m1", retries: 0, stalled_ms: null },
    ],
  }));
  assert.match(two, /\| 1 \| m1 \| 1\.0 s \| 300 \|/);
  assert.match(two, /\| 2 \| m1 \| 2\.0 s \| 500 \|/);
});

test("reproPack: xray, tools, errors and timeline sections ride along", () => {
  const pack = reproPack(PAYLOAD({
    xray: XRAY,
    intervals: {
      intervals: [{ kind: "tool", name: "bash", duration_ms: 9000, wait_ms: 0, start_at: "2026-10-25T14:05:10+00:00" }],
      unclosed_tools: ["write_file"], unclosed_approvals: [],
    },
    errors: [{ at: "2026-10-25T14:08:15+00:00", operation: "20261025-100503-bc9687", error_type: "exit 1" }],
  }));
  assert.match(pack, /## Context X-ray/);
  assert.match(pack, /1,000 bytes/);
  assert.match(pack, /user message was 10 bytes/);
  assert.match(pack, /## Tools/);
  assert.match(pack, /bash: 1 call/);
  assert.match(pack, /write_file/);
  assert.match(pack, /## Errors/);
  assert.match(pack, /exit 1/);
  assert.match(pack, /## Timeline/);
  assert.match(pack, /runtime\.session model_completed/);
});

test("reproPack: long timeline truncates with a plain count note", () => {
  const rows = Array.from({ length: 250 }, (_, i) => T("2026-01-01T00:00:00.000Z", "op " + i, null, i));
  const pack = reproPack(PAYLOAD({ timeline: rows }));
  assert.match(pack, /Timeline truncated at 200 of 250 rows/);
  assert.ok(!pack.includes("| op 249 |"));
});

test("reproPack: empty payload and missing reply degrade in plain words", () => {
  assert.match(reproPack({}), /No run selected/);
  assert.match(reproPack(PAYLOAD({ reply: "" })), /No reply recorded/);
});

test("runLabel: first non-blank prompt line, then run id", () => {
  assert.equal(runLabel(S({ prompt: "\n  fix the tests  \nmore" })), "fix the tests");
  assert.equal(runLabel(S({ prompt: "", run_id: "r1" })), "r1");
  assert.equal(runLabel(null), "Untitled run");
});

test("recentRuns: newest n, label and status only", () => {
  const rows = [1, 2, 3].map((i) => S({ run_id: "r" + i, prompt: "p" + i, status: "completed" }));
  assert.deepEqual(recentRuns(rows, 2), [
    { run_id: "r1", label: "p1", status: "completed" },
    { run_id: "r2", label: "p2", status: "completed" },
  ]);
  assert.equal(recentRuns(null).length, 0);
  assert.equal(recentRuns(Array.from({ length: 12 }, (_, i) => S({ run_id: "x" + i }))).length, 8);
});

test("breadcrumb: page name only, Overview by default", () => {
  assert.deepEqual(breadcrumb("replay"), [{ label: "Replay", to: null }]);
  assert.deepEqual(breadcrumb("xray"), [{ label: "X-ray", to: null }]);
  assert.deepEqual(breadcrumb("nope"), [{ label: "Overview", to: null }]);
});

test("needsScroll: only targets outside the viewport scroll", () => {
  assert.equal(needsScroll({ top: 700, bottom: 780 }, 800), false);
  assert.equal(needsScroll({ top: 760, bottom: 840 }, 800), true);
  assert.equal(needsScroll({ top: -10, bottom: 40 }, 800), true);
  assert.equal(needsScroll(null, 800), false);
});


test("metric medians disclose their own sample size", () => {
  assert.deepEqual(metricSummary([{ x: 10 }, { x: null }, { x: 30 }], (r) => r.x),
    { median: 20, n: 2, min: 10, max: 30 });
  assert.deepEqual(metricSummary([{ x: null }], (r) => r.x), { median: null, n: 0, min: null, max: null });
});

test("task checks never infer a pass from execution completion", () => {
  assert.equal(taskCheckText({ status: "completed" }), "Not checked");
  assert.equal(taskCheckText({ task_validation: { status: "passed" } }), "Configured checks passed");
  assert.equal(taskCheckText({ task_validation: { status: "failed" } }), "Configured checks failed");
});


test("radar counts observations per metric and requires enough values for change", () => {
  const rows = [
    RS({ run_id: "a1", harness_version: VA, model_ms: 100 }),
    RS({ run_id: "a2", harness_version: VA, model_ms: null }),
    RS({ run_id: "a3", harness_version: VA, model_ms: null }),
    RS({ run_id: "b1", harness_version: VB, model_ms: 200 }),
    RS({ run_id: "b2", harness_version: VB, model_ms: 300 }),
    RS({ run_id: "b3", harness_version: VB, model_ms: 400 }),
  ];
  const row = radarMatrix(rows).rows[0];
  assert.equal(row.cells[VA].samples.model_ms, 1);
  assert.equal(row.cells[VB].samples.model_ms, 3);
  assert.equal(row.delta.model_ms.pct, null);
  assert.notEqual(row.delta.wall_ms.diff, null);
});

test("comparison links preserve order and encode up to three distinct run IDs", () => {
  const url = new URL(comparisonHref(["a&b", "", "b", "a&b", "c", "d"]), "http://localhost");
  assert.deepEqual(url.searchParams.getAll("pick"), ["a&b", "b", "c"]);
  assert.equal(comparisonHref([]), "/compare");
});

test("same prompt choices exclude the selected run and require exact nonempty text", () => {
  const rows = ["hello", "hello!", "hello", ""].map((prompt, run_id) => ({ prompt, run_id }));
  assert.deepEqual(samePromptRuns(rows[0], rows), [rows[2]]);
  assert.deepEqual(samePromptRuns(rows[3], rows), []);
});

test("runs selection: compare takes 2 or 3, delete takes any number", () => {
  assert.deepEqual([0, 1, 2, 3, 4].map(canCompare), [false, false, true, true, false]);
  assert.equal(selectionHint(0), "Select runs to compare or delete");
  assert.equal(selectionHint(1), "1 selected. Compare needs 2 or 3");
  assert.equal(selectionHint(3), "3 selected");
  assert.equal(selectionHint(40), "40 selected. Compare needs 2 or 3");
});

test("toggleAllIds adds the listed runs, or clears them when all are selected", () => {
  assert.deepEqual(toggleAllIds(["x"], ["a", "b"]), ["x", "a", "b"]);
  assert.deepEqual(toggleAllIds(["x", "a"], ["a", "b"]), ["x", "a", "b"]);
  assert.deepEqual(toggleAllIds(["x", "a", "b"], ["a", "b"]), ["x"]);
  assert.deepEqual(toggleAllIds(["x"], []), ["x"]);
});

test("rangeText needs two observations, and shows the recorded extremes", () => {
  const ms = (v) => v + " ms";
  assert.equal(rangeText(metricSummary([{ x: 30 }, { x: 10 }, { x: 20 }], (r) => r.x), ms), "10 ms to 30 ms");
  assert.equal(rangeText(metricSummary([{ x: 30 }], (r) => r.x), ms), "");
  assert.equal(rangeText(metricSummary([], (r) => r.x), ms), "");
});

test("outputSpeed is recorded output tokens over model seconds, or null", () => {
  assert.equal(outputSpeed({ output_tokens: 500, model_ms: 10000 }), 50);
  assert.equal(outputSpeed({ output_tokens: 0, model_ms: 10000 }), 0);
  assert.equal(outputSpeed({ output_tokens: 500, model_ms: null }), null);
  assert.equal(outputSpeed({ output_tokens: null, model_ms: 10000 }), null);
  assert.equal(outputSpeed({ output_tokens: 500, model_ms: 0 }), null);
  assert.equal(outputSpeed(null), null);
  assert.equal(fmtSpeed(null), "–");
  assert.equal(fmtSpeed(42.26), "42.3 tok/s");
  assert.equal(fmtSpeed(1234.6), "1,235 tok/s");
  assert.equal(fmtSpeed(-3.21), "-3.2 tok/s");
});

test("deltaTone colours only metrics with a better direction", () => {
  assert.equal(deltaTone(100, 200, "lower"), "deltaGood");
  assert.equal(deltaTone(200, 100, "lower"), "deltaBad");
  assert.equal(deltaTone(50, 40, "higher"), "deltaGood");
  assert.equal(deltaTone(40, 50, "higher"), "deltaBad");
  assert.equal(deltaTone(100, 100, "lower"), "");
  assert.equal(deltaTone(100, null, "lower"), "");
  assert.equal(deltaTone(null, 100, "higher"), "");
  assert.equal(deltaTone(100, 200, undefined), "");
});

test("Codex totals do not imply model timing, call counts or Muse allowance", () => {
  const codex = S({ provider: "codex", model: "openai-test", calls: null,
    model_ms: null, overhead_ms: null, input_tokens: 200, output_tokens: 30,
    cost_usd: null });
  assert.equal(costUnit(codex), "unknown");
  assert.equal(runCostText(codex), "–");
  assert.equal(costReason(codex), "Codex cost is not recorded");
  assert.equal(visibleCost({ ...codex, cost_usd: 4, cost_source: "reported" }), null);
  assert.equal(outputSpeed(codex), null);
  const facts = selectedRunFacts({ selected: "r1", provider: "codex",
    sessions: [codex], events: [], time_split: {} });
  assert.equal(facts.wall, 100);
  assert.equal(facts.modelTotal, null);
  assert.equal(facts.diag, null);
  assert.equal(metricSummary([codex], (s) => s.calls).median, null);
  const legs = [S({run_id: "meta"}), codex, S({run_id: "claude", provider: "claude-code"})];
  assert.equal(canCompare(legs.length), true);
  assert.equal(metricSummary(legs.filter((s) => s.provider === "codex"), (s) => s.input_tokens).median, 200);
});
