// Code shown on the page is cut out of the real files at build time. If a
// file changes so that an excerpt can't be found, the test fails.

import compose from "../../docker-compose.yml?raw";
import budgets from "../../relay/auth/budgets.py?raw";
import chat from "../../relay/api/chat.py?raw";
import exact from "../../relay/cache/exact.py?raw";
import db from "../../relay/db.py?raw";
import breaker from "../../relay/routing/circuit_breaker.py?raw";

export interface Excerpt {
  file: string;
  code: string;
}

/** Lines from the one that is (or else contains) `from` to the one containing `to`, inclusive. */
function cut(file: string, source: string, from: string, to: string): Excerpt {
  const lines = source.replaceAll("\r\n", "\n").split("\n");
  const exact = lines.indexOf(from);
  const a = exact >= 0 ? exact : lines.findIndex((l) => l.includes(from));
  const b = lines.findIndex((l, i) => i >= a && l.includes(to));
  if (a < 0 || b < 0) return { file, code: "" };
  const part = lines.slice(a, b + 1);
  const indent = Math.min(...part.filter((l) => l.trim()).map((l) => l.length - l.trimStart().length));
  return { file, code: part.map((l) => l.slice(indent)).join("\n") };
}

export const excerpts = {
  breaker: cut("relay/routing/circuit_breaker.py", breaker, "def record_failure", "self._set(OPEN)"),
  cache: cut("relay/cache/exact.py", exact, "def normalize", "hexdigest()"),
  budget: cut("relay/auth/budgets.py", budgets, "if status.spent_dkk >= p.budget_dkk", "return status"),
  mask: cut("relay/api/chat.py", chat, "# Mask personal data first", "guard.mask_request(body)"),
  table: cut("relay/db.py", db, "class ApiKey(Base)", "revoked_at"),
  compose: cut("docker-compose.yml", compose, "  relay:", "volumes: [./data"),
};
