// Everything the page asks the gateway for.

export type Mode = "ok" | "down" | "hang";
export type KeyKind = "main" | "rate" | "budget";

export interface ProviderState {
  name: string;
  mode: Mode;
  breaker: "closed" | "open" | "half_open";
  failures: number;
  threshold: number;
  retry_in_s: number;
}

export interface State {
  providers: { primary: ProviderState; backup: ProviderState };
  rpm: number;
  budget: { spent_dkk: number; budget_dkk: number; start_dkk: number };
}

export type Cell = string | number | boolean | null;
export interface Table {
  sql: string;
  columns: Record<string, string>;
  rows: Record<string, Cell>[];
}
export type TableName = "teams" | "api_keys" | "calls";
export interface Db {
  engine: string;
  tables: Record<TableName, Table>;
}

export interface Reply {
  status: number; // 0: the gateway could not be reached
  ms: number;
  question: string;
  answer: string;
  error: string;
  path: { provider: string; outcome: string }[];
  cache: boolean;
  masked: number;
  guardrail: string;
  retryAfter: number;
  askedCache: boolean;
  row: Record<string, Cell> | null; // this message's row in the calls table
}

const LEARN = { "x-relay-learn": "1", "content-type": "application/json" };

async function learn<T>(path: string, body?: unknown): Promise<T> {
  const r = await fetch(`/learn${path}`, {
    method: body === undefined ? "GET" : "POST",
    headers: LEARN,
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  if (!r.ok) throw new Error(`${path}: HTTP ${r.status}`);
  return (await r.json()) as T;
}

export const getState = () => learn<State>("/state");
export const getDb = () => learn<Db>("/db");
export const setMode = (role: "primary" | "backup", mode: Mode) => learn<State>(`/providers/${role}`, { mode });
export const refillBudget = () => learn<State>("/budget/refill", {});

const pending = new Map<KeyKind, Promise<string>>();

/** The key for a demo: kept in this browser, made on first use. */
function getKey(kind: KeyKind, fresh = false): Promise<string> {
  const slot = `relay-key-${kind}`;
  const saved = localStorage.getItem(slot);
  if (saved && !fresh) return Promise.resolve(saved);
  let p = pending.get(kind);
  if (!p) {
    p = learn<{ key: string }>("/session", { kind })
      .then(({ key }) => {
        localStorage.setItem(slot, key);
        return key;
      })
      .finally(() => pending.delete(kind));
    pending.set(kind, p);
  }
  return p;
}

export function parsePath(header: string | null): Reply["path"] {
  return (header ?? "")
    .split(", ")
    .filter(Boolean)
    .map((part) => {
      const [provider = "", outcome = ""] = part.split("=");
      return { provider, outcome };
    });
}

export interface AskOptions {
  kind?: KeyKind;
  model?: string;
  useCache?: boolean;
  badKey?: boolean;
}

export async function ask(question: string, opts: AskOptions = {}): Promise<Reply> {
  const reply: Reply = {
    status: 0, ms: 0, question, answer: "", error: "", path: [], cache: false, masked: 0, guardrail: "", retryAfter: 0,
    askedCache: opts.useCache ?? false, row: null,
  };
  const kind = opts.kind ?? "main";
  const send = (key: string) =>
    fetch("/v1/chat/completions", {
      method: "POST",
      headers: {
        "content-type": "application/json",
        authorization: `Bearer ${key}`,
        // Most demos want to see the AI answer, not the cache.
        ...(opts.useCache ? {} : { "cache-control": "no-store" }),
      },
      body: JSON.stringify({ model: opts.model ?? "learn", messages: [{ role: "user", content: question }] }),
    });
  try {
    const key = opts.badKey ? "rk-en-forkert-noegle" : await getKey(kind);
    let t0 = performance.now();
    let r = await send(key);
    if (r.status === 401 && !opts.badKey) {
      const fresh = await getKey(kind, true); // the database was reset since the last visit
      t0 = performance.now();
      r = await send(fresh);
    }
    const body = await r.json();
    reply.ms = performance.now() - t0;
    reply.status = r.status;
    if (r.ok) reply.answer = body.choices?.[0]?.message?.content ?? "";
    else reply.error = body.error?.message ?? `HTTP ${r.status}`;
    const h = r.headers;
    reply.path = parsePath(h.get("x-relay-path"));
    reply.cache = h.get("x-relay-provider") === "cache";
    reply.masked = Number(h.get("x-relay-pii-masked") ?? 0);
    reply.guardrail = h.get("x-relay-guardrail") ?? "";
    reply.retryAfter = Number(h.get("retry-after") ?? 0);
  } catch {
    reply.error = "Siden kan ikke få fat i relay.";
  }
  return reply;
}
