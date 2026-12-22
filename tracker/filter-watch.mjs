// Noise filter for tracker/run-watch.mjs: drops self-triggered updates, bot comments,
// label-only churn, and non-actionable CI check noise before emitting a notification.

const PR_HEADER_RE = /^(.+?)\s+PR\s+"[^"]*"\s+\(https:\/\/github\.com\/([^/]+\/[^/]+)\/pull\/(\d+)\):$/;
const ACTOR_LINE_RE = /^(?:comment|code comment|review \S+) by ([^:\s]+)(?:\s+on\s+[^:]+)?:/i;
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

async function defaultCheckRequested(repo, prNumber, user, token) {
  if (!user) return false;
  const res = await fetch(`https://api.github.com/repos/${repo}/pulls/${prNumber}/requested_reviewers`, {
    headers: {
      Accept: "application/vnd.github+json",
      "User-Agent": "issue-tracker-guard",
      ...(token ? { Authorization: `Bearer ${token}` } : {}),
    },
  });
  if (!res.ok) return false;
  const data = await res.json();
  return Array.isArray(data.users) && data.users.some(u => u && u.login && u.login.toLowerCase() === user.toLowerCase());
}

export async function filterTrackerBody(body, { user = "", token = "", checkRequested = defaultCheckRequested } = {}) {
  const blocks = parseBlocks(body);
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
    let sawUpdatedOnly = false;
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
      if (LABELS_ONLY_RE.test(detail)) {
        sawLabelOnly = true;
        continue;
      }
      keptDetails.push(detail);
    }

    if (prMatch && keptDetails.length === 0 && (sawUpdatedOnly || sawLabelOnly) && user) {
      const [, , repo, prNum] = prMatch;
      try {
        if (await checkRequested(repo, Number(prNum), user, token)) {
          keptDetails.push(`review requested for ${user}`);
        }
      } catch {}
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
