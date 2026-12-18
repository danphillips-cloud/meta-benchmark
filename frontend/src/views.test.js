import { test, after } from "node:test";
import assert from "node:assert/strict";
import { mkdtemp, rm } from "node:fs/promises";
import { dirname, join } from "node:path";
import { fileURLToPath, pathToFileURL } from "node:url";
import { build } from "esbuild";
import React from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { MemoryRouter } from "react-router";

// Compile the actual views with the existing build dependency. Keep React
// external so the renderer and views share the same hooks runtime.
const src = dirname(fileURLToPath(import.meta.url));
const temp = await mkdtemp(join(src, "../.view-tests-"));
after(() => rm(temp, { recursive: true, force: true }));
const output = join(temp, "views.mjs");
await build({
  stdin: { contents: `export { default as Runs, summaryText, clampPageIndex } from "./views/Runs.jsx";
    export { default as Timeline } from "./views/Timeline.jsx";
    export { default as Overview } from "./views/Overview.jsx";`, resolveDir: src },
  outfile: output, bundle: true, platform: "node", format: "esm", jsx: "automatic",
  external: ["react", "react/*", "react-dom/*", "react-router"],
});
const { Runs, summaryText, clampPageIndex, Timeline, Overview } = await import(pathToFileURL(output));
const session = { run_id: "codex-test", provider: "codex", model: "test-model",
  prompt: "ping", status: "completed", context_mode: "minimal", calls: null,
  wall_ms: 42, model_ms: null, overhead_ms: null, cost_usd: null,
  input_tokens: 11640, output_tokens: 5 };
const data = { selected: session.run_id, provider: "codex", model: "test-model",
  prompt: "ping", reply: "pong", status: "completed", events: [], timeline: [],
  sessions: [session], time_split: {}, xray: [], errors: [] };
const render = (View, payload) => renderToStaticMarkup(React.createElement(MemoryRouter,
  {}, React.createElement(View, { data: payload, sessionValue: session.run_id })));

test("Runs summary and selector render unknown calls as a dash", () => {
  const text = summaryText(data);
  assert.match(text, /– call\(s\)/);
  assert.doesNotMatch(text, /null call|undefined call/);
  const html = render(Runs, data);
  assert.match(html, /– call\(s\)/);
  assert.doesNotMatch(html, /null call|undefined call/);
});

test("finished Codex Timeline explains absent per-call telemetry", () => {
  const html = render(Timeline, data);
  assert.match(html, /Codex does not report per-call model timing/);
  assert.doesNotMatch(html, /No model calls yet/);
});

test("page index clamps into range", () => {
  assert.equal(clampPageIndex(0, 0), 0);
  assert.equal(clampPageIndex(0, 1), 0);
  assert.equal(clampPageIndex(1, 3), 1);
  assert.equal(clampPageIndex(5, 2), 1);
  assert.equal(clampPageIndex(3, 3), 2);
});

test("Delete session is disabled with nothing selected", () => {
  const empty = render(Runs, { ...data, selected: "", sessions: [] });
  assert.match(empty, /No sessions yet/);
  assert.match(empty, /<button[^>]*disabled[^>]*>Delete session</);
  const withSel = render(Runs, data);
  assert.doesNotMatch(withSel, /<button[^>]*disabled[^>]*>Delete session</);
});

test("running Codex Overview does not promise live totals", () => {
  const running = { ...data, status: "running", sessions: [{ ...session, status: "running" }] };
  const html = render(Overview, running);
  assert.match(html, /Token totals and the reply appear when it finishes/);
  assert.doesNotMatch(html, /Totals grow as calls land/);
});

test("Overview puts the reply below the prompt and above the cards", () => {
  for (const payload of [data, { ...data, reply: "" }]) {
    const html = render(Overview, payload);
    const at = (s) => { const i = html.indexOf(s); assert.notEqual(i, -1, s); return i; };
    assert.ok(at('id="latestPrompt"') < at('aria-label="Reply"'));
    assert.ok(at('aria-label="Reply"') < at('data-tour="split"'));
    assert.ok(at('aria-label="Reply"') < at("Recent runs"));
  }
  assert.match(render(Overview, data), /pong/);
  assert.match(render(Overview, { ...data, reply: "" }), /No reply recorded for this run/);
});

test("a long reply expands from the whole collapsed window", () => {
  const long = render(Overview, { ...data, reply: "word ".repeat(200) });
  assert.match(long, /class="reply collapsed" id="runReply"|id="runReply" class="reply collapsed"/);
  assert.match(long, /<button class="replyExpandHit" type="button" aria-label="Expand reply" aria-expanded="false" aria-controls="runReply" title="Expand reply">/);
  assert.doesNotMatch(long, /Show full reply/);
  // A short reply is plain text. Nothing covers it and nothing expands.
  const short = render(Overview, data);
  assert.doesNotMatch(short, /replyExpandHit|reply collapsed/);
});
