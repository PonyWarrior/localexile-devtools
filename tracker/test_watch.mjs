// Self-check for watch.js without the network: node tracker/test_watch.mjs
import { readFileSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";
import assert from "node:assert/strict";

const body = readFileSync(join(dirname(fileURLToPath(import.meta.url)), "watch.js"), "utf8");
const watch = new (async () => {}).constructor("input", "tools", body);
const item = (n, updated) => ({ repository_url: "https://api.github.com/repos/LocalExile/LocalExile", number: n, title: `t${n}`,
  html_url: `u${n}`, updated_at: updated, state: "open", labels: [], assignees: [], comments: 0 });
let delay = 0, calls = 0;
globalThis.fetch = async (url) => {
  calls++;
  await new Promise(r => setTimeout(r, delay));
  const body = url.includes("/search/issues") ? { items: [item(1, "b"), item(2, "b")] } : [];
  return { ok: true, json: async () => body };
};
const seed = { runs: 1, items: { 1: { updated: "a", state: "open", labels: "", assignees: "", checks: "", merged: false },
  2: { updated: "a", state: "open", labels: "", assignees: "", checks: "", merged: false } } };

// Search takes longer than the budget: every item is deferred, its old state kept.
delay = 30;
let out = await watch({ state: structuredClone(seed), args: { user: "me", budgetMs: 10 } });
assert.equal(out.state.items[1].updated, "a");
assert.equal(out.state.items[2].updated, "a");
assert.match(out.send.prompt, /2 tracked items not checked this run/);

// Within the budget: both items are checked and updated.
delay = 0; calls = 0;
out = await watch({ state: structuredClone(seed), args: { user: "me" } });
assert.equal(out.state.items[1].updated, "b");
assert.equal(out.state.items[2].updated, "b");
assert.doesNotMatch(out.send.prompt, /not checked/);
console.log("test_watch: ok");
