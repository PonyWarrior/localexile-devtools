// Issue/PR watcher: reports changes on every issue/PR in a GitHub org that involves you (authored, assigned,
// mentioned, commented, reviewed): new comments, reviews, code comments, labels, assignees, state, CI checks, merges.
// Runs as an OpenCode Code Mode automation body (see tracker/README.md), or from a shell with `node tracker/run-watch.mjs`.
// input.args: { user: "<your GitHub login>", org: "LocalExile", mainRepo: "LocalExile/LocalExile",
//               extraRepos: ["owner/repo", ...] (optional: repos outside the org, e.g. a mod repo where you have a PR),
//               syncAutomation: "<name of the automation running tracker/sync.ps1>" (optional), seed: <old state> (optional),
//               token: "<GitHub token>" (optional but recommended, e.g. the output of `gh auth token`),
//               budgetMs: 18000 (optional: time budget per run in ms, see below; 0 defers everything) }
// Without args.token the GitHub API allows 60 core requests/hour per IP; with it, 5000/hour. Only changed items cost
// extra calls, but a few dozen tracked items can still exhaust 60/hour, and a failed run saves no state (see README).
const args = (input && input.args) || {};
const ME = args.user, ORG = args.org || "LocalExile", MAIN = args.mainRepo || "LocalExile/LocalExile", API = "https://api.github.com";
if (!ME) throw new Error("args.user (your GitHub login) is required");
// args.seed carries the old state over when the automation is recreated to change its code.
const st = (input && input.state) || (args.seed && args.seed.items ? args.seed : null) || { items: {} };
// Read both older object seeds and compact automation state.
for (const [k, v] of Object.entries(st.items)) {
  if (Array.isArray(v)) st.items[k] = { updated: v[0], state: v[1], labels: v[2], assignees: v[3], checks: v[4], merged: !!v[5] };
}
const runs = st.runs || 0;  // runs before this one: 0 = first sight, which reports nothing old
st.runs = runs + 1;
const get = async (p) => {
  const r = await fetch(API + p, { headers: { Accept: "application/vnd.github+json", "User-Agent": "localexile-devtools-tracker",
    ...(args.token ? { Authorization: `Bearer ${args.token}` } : {}) } });
  if (!r.ok) throw new Error(`${r.status} ${p}: ${(await r.text()).slice(0, 200)}`);
  return r.json();
};
const short = (s) => (s || "").replace(/\s+/g, " ").slice(0, 300);

const EXTRA = args.extraRepos || [];
// Observed with OpenCode's automation runner (2026-12): a Code Mode run is stopped at 30 s and then saves no state, so
// the same work repeats and times out forever. Past the budget, leave the remaining items unchanged (their old state
// stays) and check them first next run, in the order they were left (so a backlog of several runs rotates through
// every item). The budget is checked between items only; one item makes up to 6 calls, which the 12 s of headroom
// covers. run-watch.mjs (no such limit) passes Infinity.
const BUDGET = args.budgetMs ?? 18000, t0 = Date.now(), late = [];
const due = new Map((st.deferred || []).map((k, i) => [k, i])), quiet = new Set(st.quiet || []);
// Main-repo items are keyed by bare number; other repos by "owner/repo#n".
const repoOf = it => it.repository_url.split("/repos/")[1], keyOf = it => repoOf(it) === MAIN ? String(it.number) : `${repoOf(it)}#${it.number}`;
const search = await get(`/search/issues?q=${encodeURIComponent(`org:${ORG} ${EXTRA.map(r => `repo:${r} `).join("")}involves:${ME}`)}&sort=updated&order=desc&per_page=100`);
if (args.watchRepos?.length) {
  const query = args.watchRepos.map(r => `repo:${r}`).join(" ");
  const watched = await get(`/search/issues?q=${encodeURIComponent(query)}&sort=updated&order=desc&per_page=100`);
  const seen = new Set(search.items.map(keyOf));
  search.items.push(...watched.items.filter(it => !seen.has(keyOf(it))));
}
const events = [];
const author = c => c.author?.login || c.commit.author.name;
const summary = c => `${c.sha.slice(0, 9)} by ${author(c)}: ${short(c.commit.message.split("\n")[0]).slice(0, 80)}`;
const mine = login => login?.toLowerCase() === ME.toLowerCase();
const follow = st.follow = (st.follow || []).filter(w => Date.now() - Date.parse(w.since) < 7 * 864e5);
const isChanged = it => { const p = st.items[keyOf(it)]; return !p || p.updated !== it.updated_at; };
for (const it of [...search.items].sort((a, b) => (isChanged(a) === isChanged(b) ? (due.get(keyOf(a)) ?? due.size) - (due.get(keyOf(b)) ?? due.size) : (isChanged(a) ? -1 : 1)))) {
  const REPO = repoOf(it), n = it.number, isPr = !!it.pull_request, key = keyOf(it);
  if (Date.now() - t0 > BUDGET) { late.push(key); continue; }
  const ref = REPO === MAIN ? `#${n}` : `${REPO}#${n}`, prev = st.items[key];
  const cur = { updated: it.updated_at, state: it.state, labels: it.labels.map(l => l.name).sort().join(","),
    assignees: it.assignees.map(a => a.login).sort().join(","), checks: prev ? prev.checks : "", merged: prev ? prev.merged : !!(it.pull_request && it.pull_request.merged_at) };
  const lines = [];
  if (prev && prev.updated !== cur.updated) {
    if (prev.state !== cur.state) lines.push(`state ${prev.state} -> ${cur.state}`);
    if (prev.labels !== cur.labels) lines.push(`labels: ${cur.labels || "(none)"}`);
    if (prev.assignees !== cur.assignees) lines.push(`assignees: ${cur.assignees || "(none)"}`);
    const comments = await get(`/repos/${REPO}/issues/${n}/comments?since=${prev.updated}&per_page=30`);
    for (const c of comments) if (c.user.login !== ME && c.updated_at > prev.updated) lines.push(`comment by ${c.user.login}: ${short(c.body)}`);
    if (isPr) {
      const reviews = await get(`/repos/${REPO}/pulls/${n}/reviews?per_page=100`);
      for (const r of reviews) if (r.user.login !== ME && r.submitted_at > prev.updated) lines.push(`review ${r.state} by ${r.user.login}: ${short(r.body)}`);
      const rc = await get(`/repos/${REPO}/pulls/${n}/comments?since=${prev.updated}&per_page=50`);
      for (const c of rc) if (c.user.login !== ME && c.updated_at > prev.updated) lines.push(`code comment by ${c.user.login} on ${c.path}:${c.line || c.original_line}: ${short(c.body)}`);
    }
    if (!lines.length) lines.push("updated (no new comments from others; check timeline)");
  }
  // CI status does not bump updated_at, so poll checks for open PRs: every other run (3 calls per PR against
  // the 60/h unauthenticated limit), and at once when the PR changed or is new. A deferred PR is always polled when
  // reached (it may have missed its turn; a few calls more, which is simpler than tracking which turn it missed).
  let pr;
  if (isPr && !cur.merged && it.state === "open" && (!prev || prev.updated !== cur.updated || runs % 2 === 0 || due.has(key))) {
    pr = await get(`/repos/${REPO}/pulls/${n}`);
  }
  if (pr && !pr.merged) {
    const cr = await get(`/repos/${REPO}/commits/${pr.head.sha}/check-runs?per_page=100`);
    const pending = cr.check_runs.filter(r => r.status !== "completed").length;
    // A push triggers duplicate runs of a check; the cancelled ones are noise when another run of that check exists.
    const runsOf = name => cr.check_runs.filter(r => r.name === name);
    const failed = cr.check_runs.filter(r => r.status === "completed" && !["success", "skipped", "neutral"].includes(r.conclusion)
      && !(r.conclusion === "cancelled" && runsOf(r.name).some(o => o.conclusion !== "cancelled"))).map(r => r.name);
    // A fork PR's pull_request workflows wait for a maintainer's approval (run conclusion action_required) and create no check runs until then.
    const wr = await get(`/repos/${REPO}/actions/runs?head_sha=${pr.head.sha}&per_page=50`);
    const waiting = wr.workflow_runs.filter(r => r.conclusion === "action_required").map(r => r.name);
    cur.checks = `${pr.head.sha.slice(0, 7)} ${pending ? `${pending} pending` : failed.length ? `FAILED: ${failed.join(", ")}` : "all passed"}${waiting.length ? `, awaiting maintainer approval: ${waiting.join(", ")}` : ""} ${pr.mergeable_state}`;
    if (prev && prev.checks !== cur.checks) lines.push(`checks: ${cur.checks}`);
  }
  const mergedAt = pr?.merged_at || it.pull_request?.merged_at;
  if (mergedAt) cur.merged = true;
  if (prev && !prev.merged && mergedAt) {
    lines.push("MERGED");
    if (mine(it.user?.login)) {
      const commits = await get(`/repos/${REPO}/pulls/${n}/commits?per_page=100`);
      const others = commits.filter(c => !mine(author(c)));
      if (others.length) lines.push("Other authors before merge: " + others.slice(0, 8).map(summary).join("; "));
      pr ??= await get(`/repos/${REPO}/pulls/${n}`);
      const last = commits.filter(c => mine(author(c))).at(-1);
      if (last && pr.merge_commit_sha) lines.push(`Compare: git diff ${last.sha} ${pr.merge_commit_sha}`);
      follow.push({ repo: REPO, n, since: mergedAt, merge: pr.merge_commit_sha });
    }
  }
  st.items[key] = cur;
  if (lines.length && prev) events.push(`${ref} ${isPr ? "PR" : "issue"} "${it.title}" (${it.html_url}):\n  - ${lines.join("\n  - ")}`);
  else if (!prev && runs > 0 && !quiet.has(key)) {
    // Bots (e.g. PR hygiene) comment right after a PR opens, before first sight: report existing comments too.
    const existing = it.comments ? (await get(`/repos/${REPO}/issues/${n}/comments?per_page=30`)).filter(c => c.user.login !== ME).map(c => `comment by ${c.user.login}: ${short(c.body)}`) : [];
    events.push(`${ref} ${isPr ? "PR" : "issue"} "${it.title}" (${it.html_url}): now tracked (${it.state})${existing.map(l => `\n  - ${l}`).join("")}`);
  }
}
// Skip the merge commit itself, which often names the PR.
for (const w of follow) {
  if (Date.now() - t0 > BUDGET || (w.checked != null && Date.now() - w.checked < 55 * 6e4)) continue;
  const commits = await get(`/repos/${w.repo}/commits?since=${w.since}&per_page=50`);
  const mentions = new RegExp("#" + w.n + "\\b");
  const hits = commits.filter(c => c.sha !== w.merge && !mine(author(c)) && mentions.test(c.commit.message));
  const fresh = hits.filter(c => !w.seen?.includes(c.sha)).slice(0, 5);
  if (fresh.length) events.push(`${w.repo}#${w.n} mentioned after merge: ${fresh.map(summary).join("; ")}`);
  w.seen = hits.filter(c => fresh.includes(c) || w.seen?.includes(c.sha)).map(c => c.sha);
  w.checked = Date.now();
}
st.deferred = late;
// Items deferred on first sight stay first sight (no "now tracked" flood) until a run reaches them.
st.quiet = late.filter(k => runs === 0 || quiet.has(k));
// Optional: forward upstream-sync alerts from the automation running tracker/sync.ps1; it re-emits them for an hour, dedup here.
if (args.syncAutomation && typeof tools !== "undefined" && tools && tools.automation) {
  const sync = (await tools.automation.list()).automations.find(a => a.name === args.syncAutomation);
  if (!sync || sync.status !== "active") events.push(`Upstream sync automation "${args.syncAutomation}" is missing or not active.`);
  else if (sync.lastRunAt && sync.lastRunAt !== st.syncRun) {
    st.syncRun = sync.lastRunAt;
    if (sync.lastOutcome === "failed") events.push(`Upstream sync run failed: ${short(sync.lastOutput)}`);
    const seen = new Set(st.syncSeen || []);
    const fresh = (sync.lastOutput || "").split("\n").map(l => l.trim()).filter(l => l.startsWith("ALERT") && !seen.has(l));
    if (fresh.length) events.push(`Upstream commits affecting work in progress:\n  - ${fresh.join("\n  - ")}`);
    st.syncSeen = [...seen, ...fresh].slice(-200);
  }
}
// Keep the shell state readable. Automation runners can have a small return-size limit.
if (typeof tools !== "undefined" && tools) {
  for (const [k, v] of Object.entries(st.items)) st.items[k] = [v.updated, v.state, v.labels, v.assignees, v.checks, +v.merged];
}
if (!events.length) return { state: st };  // a deferral alone does not wake the session
if (late.length) events.push(`(${late.length} ${late.length === 1 ? "item" : "items"} not checked this run; the next run checks them first)`);
return { state: st, send: { prompt: `[issue tracker] Changes on tracked ${ORG} items:\n${events.join("\n")}\n\nReview each (gh issue view / gh pr view --comments), respond or act per the project's CONTRIBUTING.md, and update the related work.` } };
