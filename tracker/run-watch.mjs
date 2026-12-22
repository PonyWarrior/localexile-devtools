// Run tracker/watch.js once from a shell (Node 18+), without OpenCode:
//   node tracker/run-watch.mjs            (settings from [tracker] in devtools.toml, via devtools_config.py;
//                                          set GITHUB_TOKEN, e.g. from `gh auth token`, for 5000 API requests/hour)
// Keeps its state in tracker/watch-state.json and prints the changes since the last run (nothing on the first run).
// Schedule it with Task Scheduler or cron, e.g. every 10 minutes.
import { readFileSync, writeFileSync, existsSync } from "node:fs";
import { execFileSync } from "node:child_process";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";
import { filterTrackerBody } from "./filter-watch.mjs";

const here = dirname(fileURLToPath(import.meta.url));
const execOpts = { encoding: "utf8", windowsHide: true };
const cfg = JSON.parse(execFileSync(process.env.PYTHON || "python", [join(here, "..", "devtools_config.py"), "--json"], execOpts));
const t = cfg.tracker;
let token = process.env.GITHUB_TOKEN;
if (!token) {
  try { token = execFileSync("gh", ["auth", "token"], { ...execOpts, stdio: ["ignore", "pipe", "ignore"] }).trim() || undefined; } catch {}
}
const stateFile = join(here, "watch-state.json");
const state = existsSync(stateFile) ? JSON.parse(readFileSync(stateFile, "utf8")) : null;
const body = readFileSync(join(here, "watch.js"), "utf8");
const AsyncFunction = (async () => {}).constructor;
const watch = new AsyncFunction("input", "tools", body);
const out = await watch({ state, args: { user: t.github_user, org: t.org, mainRepo: t.main_repo, extraRepos: t.extra_repos, watchRepos: t.watch_repos, token, budgetMs: Infinity } }, undefined);
writeFileSync(stateFile, JSON.stringify(out.state, null, 1));
if (out.send) {
  const raw = out.send.prompt;
  const prefix = `[issue tracker] Changes on tracked ${t.org} items:\n`;
  const bodyText = raw.startsWith(prefix) ? raw.slice(prefix.length) : raw;
  const [eventsPart, ...rest] = bodyText.split("\n\nReview each ");
  const filtered = await filterTrackerBody(eventsPart, { user: t.github_user, token, config: t.filter });
  if (filtered.body.trim()) {
    const suffix = rest.length ? `\n\nReview each ${rest.join("\n\nReview each ")}` : "";
    console.log((raw.startsWith(prefix) ? prefix : "") + filtered.body + suffix);
  }
}
