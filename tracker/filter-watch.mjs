// Configurable noise filter for tracker/run-watch.mjs: drops non-actionable churn
// according to [tracker.filter] in devtools.toml before emitting a notification.

const PR_HEADER_RE = /^(.+?)\s+PR\s+"[^"]*"\s+\(https:\/\/github\.com\/([^/]+\/[^/]+)\/pull\/(\d+)\):$/;
const ACTOR_LINE_RE = /^(?:comment|code comment|review \S+) by ([^:\s]+)(?:\s+on\s+[^:]+)?:/i;
const CHECKS_RE = /^checks:\s+[0-9a-f]{7,}\s+/i;
const CHECKS_NOISE_RE = /^checks:\s+[0-9a-f]{7,}\s+(?:\d+\s+pending\b|all passed\s+(?:blocked|dirty|unknown|behind)$)/i;
const UPDATED_ONLY_RE = /^updated \(no new comments from others; check timeline\)$/i;
const LABELS_ONLY_RE = /^labels:/i;

export const DEFAULT_FILTER_CONFIG = Object.freeze({
  enabled: true,
  ignore_self: true,
  ignore_bots: true,
  ignore_label_only: true,
  ignore_pending_checks: true,
  ignore_checks_on_others: true,
  ignore_updated_without_review_request: true,
  drop_patterns: [],
});

export function isIgnoredActor(login, user, cfg) {
  if (!login) return false;
  if (cfg.ignore_self && user && login.toLowerCase() === user.toLowerCase()) return true;
  if (cfg.ignore_bots && /\[bot\]$/i.test(login)) return true;
  return false;
}

export function parseBlocks(body) {
  const blocks = [];
  for (const rawLine of body.split("\n")) {
    const line = rawLine.replace(/\r$/, "");
    if (!line.trim()) continue;
    if (line.startsWith("  - ") && blocks.length) {
      blocks[blocks.length - 1].details.push(line.slice(4));
    } else {
      blocks.push({ header: line, details: [] });
    }
  }
  return blocks;
}

async function defaultGetPrMeta(repo, prNumber, user, token) {
  const res = await fetch(`https://api.github.com/repos/${repo}/pulls/${prNumber}`, {
    headers: {
      Accept: "application/vnd.github+json",
      "User-Agent": "issue-tracker-guard",
      ...(token ? { Authorization: `Bearer ${token}` } : {}),
    },
  });
  if (!res.ok) return { author: "", requested: false };
  const data = await res.json();
  const author = (data.user && data.user.login) || "";
  const requested = Boolean(user) && Array.isArray(data.requested_reviewers) &&
    data.requested_reviewers.some(u => u && u.login && u.login.toLowerCase() === user.toLowerCase());
  return { author, requested };
}

function compilePatterns(patterns) {
  const out = [];
  for (const p of Array.isArray(patterns) ? patterns : []) {
    if (typeof p !== "string" || !p) continue;
    try { out.push(new RegExp(p, "i")); } catch {}
  }
  return out;
}

export async function filterTrackerBody(
  body,
  { user = "", token = "", config = {}, getPrMeta = defaultGetPrMeta, checkRequested } = {},
) {
  const cfg = { ...DEFAULT_FILTER_CONFIG, ...(config || {}) };
  const blocks = parseBlocks(body);
  if (!cfg.enabled) {
    return { body, kept: blocks.length, dropped: 0 };
  }

  const extraDropRes = compilePatterns(cfg.drop_patterns);
  const fetchMeta = async (repo, prNum) => {
    if (checkRequested) {
      return { author: "", requested: await checkRequested(repo, prNum, user, token) };
    }
    return getPrMeta(repo, prNum, user, token);
  };

  const keptBlocks = [];
  let dropped = 0;

  for (const block of blocks) {
    const prMatch = block.header.match(PR_HEADER_RE);
    const isItemBlock = !!prMatch || /\bissue\s+"[^"]*"\s+\(https:\/\/github\.com\//.test(block.header);
    if (!isItemBlock || block.details.length === 0) {
      keptBlocks.push(block);
      continue;
    }

    const keptDetails = [];
    const deferredChecks = [];
    let sawUpdatedOnly = false;
    let sawLabelOnly = false;

    for (const detail of block.details) {
      if (extraDropRes.some(re => re.test(detail))) {
        continue;
      }
      if (cfg.ignore_updated_without_review_request && UPDATED_ONLY_RE.test(detail)) {
        sawUpdatedOnly = true;
        continue;
      }
      const actorMatch = detail.match(ACTOR_LINE_RE);
      if (actorMatch && isIgnoredActor(actorMatch[1], user, cfg)) {
        continue;
      }
      if (cfg.ignore_pending_checks && CHECKS_NOISE_RE.test(detail)) {
        continue;
      }
      if (cfg.ignore_checks_on_others && user && prMatch && CHECKS_RE.test(detail)) {
        deferredChecks.push(detail);
        continue;
      }
      if (cfg.ignore_label_only && LABELS_ONLY_RE.test(detail)) {
        sawLabelOnly = true;
        continue;
      }
      keptDetails.push(detail);
    }

    const needReviewCheck = Boolean(
      prMatch && user && keptDetails.length === 0 && (sawUpdatedOnly || sawLabelOnly),
    );
    let meta = null;
    if (prMatch && (deferredChecks.length > 0 || needReviewCheck)) {
      const [, , repo, prNum] = prMatch;
      try {
        meta = await fetchMeta(repo, Number(prNum));
      } catch {
        meta = { author: "", requested: false };
      }
    }

    if (deferredChecks.length > 0 && meta && meta.author.toLowerCase() === user.toLowerCase()) {
      keptDetails.push(...deferredChecks);
    }

    if (needReviewCheck && meta && meta.requested) {
      keptDetails.push(`review requested for ${user}`);
    }

    if (keptDetails.length > 0) {
      keptBlocks.push({ header: block.header, details: keptDetails });
    } else {
      dropped++;
    }
  }

  const outBody = keptBlocks
    .map(b => b.details.length ? `${b.header}\n  - ${b.details.join("\n  - ")}` : b.header)
    .join("\n");

  return { body: outBody, kept: keptBlocks.length, dropped };
}
