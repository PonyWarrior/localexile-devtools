import assert from "node:assert/strict";
import { filterTrackerBody } from "./filter-watch.mjs";

const user = "example-dev";

// 1. Self-triggered updates, bot comments, pending/blocked/dirty checks, and label-only churn are dropped.
const noisy = [
  '#101 PR "fix(a)" (https://github.com/org/repo/pull/101):',
  '  - updated (no new comments from others; check timeline)',
  '#102 PR "feat(b)" (https://github.com/org/repo/pull/102):',
  '  - comment by github-actions[bot]: <!-- pr-hygiene --> Warnings (1)',
  '  - checks: 3b8b4d6 all passed blocked',
  '  - labels: BLOCKED',
  '#103 PR "fix(c)" (https://github.com/org/repo/pull/103):',
  '  - checks: 2886698 all passed dirty',
  '#104 PR "feat(d)" (https://github.com/org/repo/pull/104):',
  '  - checks: 2572eb7 1 pending blocked',
].join("\n");

const r1 = await filterTrackerBody(noisy, { user, checkRequested: async () => false });
assert.equal(r1.body, "");
assert.equal(r1.kept, 0);
assert.equal(r1.dropped, 4);

// 2. Formal review request with no comment is kept and surfaced clearly.
const reqOnly = [
  '#101 PR "fix(a)" (https://github.com/org/repo/pull/101):',
  '  - updated (no new comments from others; check timeline)',
].join("\n");
const r2 = await filterTrackerBody(reqOnly, {
  user,
  checkRequested: async (repo, num, u) => repo === "org/repo" && num === 101 && u === user,
});
assert.equal(r2.kept, 1);
assert.match(r2.body, /review requested for example-dev/);

// 3. Human comments, own-PR CI failures, and upstream sync alerts are kept while bot & other-author CI noise is stripped.
const mixed = [
  '#102 PR "feat(b)" (https://github.com/org/repo/pull/102):',
  '  - comment by github-actions[bot]: <!-- pr-hygiene --> Warnings',
  '  - comment by contributor: Fixed in abc1234',
  '  - checks: abc1234 all passed blocked',
  '#106 PR "fix(f)" (https://github.com/org/repo/pull/106):',
  '  - checks: e6e2b7a FAILED: pr-hygiene blocked',
  '#105 PR "feat(e)" (https://github.com/org/repo/pull/105):',
  '  - checks: 2a1760a FAILED: tests clean',
  'Upstream commits affecting work in progress:',
  '  - ALERT branch feat/foo: touches Bar.cs',
].join("\n");
const r3 = await filterTrackerBody(mixed, {
  user,
  getPrMeta: async (_repo, num) => ({ author: num === 105 ? user : "other-dev", requested: false }),
});
assert.equal(r3.kept, 3);
assert.equal(r3.dropped, 1);
assert.doesNotMatch(r3.body, /github-actions\[bot\]/);
assert.doesNotMatch(r3.body, /all passed blocked/);
assert.doesNotMatch(r3.body, /#106/);
assert.match(r3.body, /comment by contributor/);
assert.match(r3.body, /FAILED: tests clean/);
assert.match(r3.body, /ALERT branch feat\/foo/);

// 4. Users can disable individual rules, turn off the filter, or add custom drop_patterns.
const r4 = await filterTrackerBody(mixed, {
  user,
  config: { ignore_checks_on_others: false, drop_patterns: ["Fixed in"] },
  getPrMeta: async () => ({ author: "other-dev", requested: false }),
});
assert.match(r4.body, /#106/);
assert.doesNotMatch(r4.body, /Fixed in abc1234/);

const r5 = await filterTrackerBody(noisy, { user, config: { enabled: false } });
assert.equal(r5.body, noisy);
assert.equal(r5.dropped, 0);

console.log("test_filter: ok");
