// Self-check for watch.js without the network: node tracker/test_watch.mjs
import { readFileSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";
import assert from "node:assert/strict";

const body = readFileSync(join(dirname(fileURLToPath(import.meta.url)), "watch.js"), "utf8");
const watch = new (async () => {}).constructor("input", "tools", body);
const item = (n, updated) => ({ repository_url: "https://api.github.com/repos/LocalExile/LocalExile", number: n, title: `t${n}`,
  html_url: `u${n}`, updated_at: updated, state: "open", labels: [], assignees: [], comments: 0 });
// A fake clock: each call advances it by its delay, so the test does not depend on timer resolution.
let searchDelay = 0, callDelay = 0, now = 0;
Date.now = () => now;
globalThis.fetch = async (url) => {
  const search = url.includes("/search/issues");
  now += search ? searchDelay : callDelay;
  const body = search ? { items: [item(1, "b"), item(2, "b")] } : [];
  return { ok: true, json: async () => body };
};
const old = { updated: "a", state: "open", labels: "", assignees: "", checks: "", merged: false };
const seed = { runs: 1, items: { 1: { ...old }, 2: { ...old } } };
const run = (state, budgetMs) => watch({ state: structuredClone(state), args: { user: "me", budgetMs } });

// Search alone takes longer than the budget: every item is deferred with its old state kept, and a deferral with
// nothing else to report does not wake the session.
searchDelay = 60;
let out = await run(seed, 25);
assert.equal(out.state.items[1].updated, "a");
assert.equal(out.state.items[2].updated, "a");
assert.deepEqual(out.state.deferred, ["1", "2"]);
assert.equal(out.send, undefined);

// Within the budget: both items are checked and updated.
searchDelay = 0;
out = await run(seed);
assert.equal(out.state.items[1].updated, "b");
assert.equal(out.state.items[2].updated, "b");
assert.doesNotMatch(out.send.prompt, /not checked/);

// Budget runs out after the first item (its comments call is slow): #1 updated and reported, #2 deferred.
callDelay = 60;
out = await run(seed, 25);
assert.equal(out.state.items[1].updated, "b");
assert.equal(out.state.items[2].updated, "a");
assert.match(out.send.prompt, /#1 issue[\s\S]*1 items not checked this run/);
// The next run checks the deferred #2 first and reports its change.
out = await run(out.state, 25);
assert.equal(out.state.items[2].updated, "b");
assert.match(out.send.prompt, /#2 issue/);
assert.deepEqual(out.state.deferred, ["1"]);  // the slow #2 used the budget, so #1 waits its turn

// First sight cut short: the deferred items stay first sight, so the next run does not report them as "now tracked".
searchDelay = 60; callDelay = 0;
out = await run({ items: {} }, 25);
assert.deepEqual(out.state.quiet, ["1", "2"]);
searchDelay = 0;
out = await run(out.state);
assert.equal(out.send, undefined);
assert.equal(out.state.items[1].updated, "b");
assert.deepEqual(out.state.quiet, []);
console.log("test_watch: ok");
