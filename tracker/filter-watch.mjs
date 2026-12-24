// Noise filter for tracker/run-watch.mjs: drops self-triggered updates, bot comments,
// label-only churn, robot-branch sync alerts, and non-actionable CI check noise before emitting a notification.

const PR_HEADER_RE = /^(.+?)\s+PR\s+"[^"]*"\s+\(https:\/\/github\.com\/([^/]+\/[^/]+)\/pull\/(\d+)\):(?:\s+now tracked \(open\))?$/i;
const NOW_TRACKED_PR_RE = /:\s+now tracked \(open\)$/i;
const UPSTREAM_ALERT_HEADER_RE = /^Upstream commits affecting work in progress:$/i;
const ROBOT_BRANCH_ALERT_RE = /^ALERT branch rb\//i;
const ACTOR_LINE_RE = /^(?:comment|code comment|review \S+) by ([^:\s]+)(?:\s+on\s+[^:]+)?:/i;
const CHECKS_RE = /^checks:\s+[0-9a-f]{7,}\s+/i;
const CHECKS_NOISE_RE = /^checks:\s+[0-9a-f]{7,}\s+(?:\d+\s+pending\b|all passed\s+(?:blocked|dirty|unknown|behind)$)/i;
const UPDATED_ONLY_RE = /^updated \(no new comments from others; check timeline\)$/i;
const LABELS_ONLY_RE = /^labels:/i;

export function isBotOrSelf(login, user) {
  if (!login) return false;
  if (user && login.toLowerCase() === user.toLowerCase()) return true;
  return /\[bot\]$/i.test(login);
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
  if (!user) return { author: "", requested: false };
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
  const requested = Array.isArray(data.requested_reviewers) &&
    data.requested_reviewers.some(u => u && u.login && u.login.toLowerCase() === user.toLowerCase());
  return { author, requested };
}

export async function filterTrackerBody(
  body,
  { user = "", token = "", ignoreChecksOnOthers = true, getPrMeta = defaultGetPrMeta, checkRequested } = {},
) {
  const blocks = parseBlocks(body);
  const keptBlocks = [];
  let dropped = 0;

  const fetchMeta = async (repo, prNum) => {
    if (checkRequested) {
      return { author: "", requested: await checkRequested(repo, prNum, user, token) };
    }
    return getPrMeta(repo, prNum, user, token);
  };

  for (const block of blocks) {
    // Drop upstream sync alerts for throwaway robot-check branches (rb/*).
    if (UPSTREAM_ALERT_HEADER_RE.test(block.header)) {
      const keptAlerts = block.details.filter(d => !ROBOT_BRANCH_ALERT_RE.test(d));
      if (keptAlerts.length > 0) {
        keptBlocks.push({ header: block.header, details: keptAlerts });
      } else {
        dropped++;
      }
      continue;
    }

    const prMatch = block.header.match(PR_HEADER_RE);
    const isNowTracked = !!prMatch && NOW_TRACKED_PR_RE.test(block.header);
    const isItemBlock = !!prMatch || /\bissue\s+"[^"]*"\s+\(https:\/\/github\.com\//.test(block.header);
    if (!isItemBlock || (block.details.length === 0 && !isNowTracked)) {
      keptBlocks.push(block);
      continue;
    }

    const keptDetails = [];
    const deferredChecks = [];
    let sawUpdatedOnly = isNowTracked;
    let sawLabelOnly = false;

    for (const detail of block.details) {
      if (UPDATED_ONLY_RE.test(detail)) {
        sawUpdatedOnly = true;
        continue;
      }
      const actorMatch = detail.match(ACTOR_LINE_RE);
      if (actorMatch && isBotOrSelf(actorMatch[1], user)) {
        continue;
      }
      if (CHECKS_NOISE_RE.test(detail)) {
        continue;
      }
      if (ignoreChecksOnOthers && user && prMatch && CHECKS_RE.test(detail)) {
        deferredChecks.push(detail);
        continue;
      }
      if (LABELS_ONLY_RE.test(detail)) {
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
