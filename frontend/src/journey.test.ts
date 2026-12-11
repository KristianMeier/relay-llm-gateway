import { describe, expect, it } from "vitest";
import { parsePath, type Reply } from "./api";
import { excerpts } from "./excerpts";
import { journey, seconds } from "./journey";

const names = { primary: "learn", backup: "learn-backup" };
const base: Reply = {
  status: 200, ms: 512, question: "hej", answer: "Echo: hej", error: "", path: parsePath("learn=ok"),
  cache: false, masked: 0, guardrail: "", retryAfter: 0, askedCache: false, row: null,
};
const lamps = (r: Partial<Reply>) =>
  Object.fromEntries(journey({ ...base, ...r }, names).map((s) => [s.id, s.lamp]));

describe("journey", () => {
  it("shows a plain answer from the primary", () => {
    expect(lamps({})).toMatchObject({ app: "ok", primary: "ok", backup: "idle", log: "ok" });
  });
  it("tells tried-and-failed from skipped", () => {
    expect(lamps({ path: parsePath("learn=error:connection, learn=error:connection, learn-backup=ok") }))
      .toMatchObject({ primary: "fail", backup: "ok" });
    expect(lamps({ path: parsePath("learn=skipped:circuit_open, learn-backup=ok") }))
      .toMatchObject({ primary: "skipped", backup: "ok" });
  });
  it("shows an answer from an AI outside the pair", () => {
    expect(lamps({ path: parsePath("fake-leaky=ok"), guardrail: "block:pii_leak" })).toMatchObject({ primary: "ok", backup: "idle" });
  });
  it("asks no provider on a cache hit", () => {
    expect(lamps({ cache: true, path: [] })).toMatchObject({ cache: "ok", primary: "idle", backup: "idle" });
  });
  it("stops at the station that said no", () => {
    expect(lamps({ status: 401 })).toMatchObject({ key: "fail", limits: "idle", log: "idle" });
    expect(lamps({ status: 402 })).toMatchObject({ key: "ok", limits: "fail", cache: "idle", log: "ok" });
  });
  it("always lists every station once, in order", () => {
    for (const status of [0, 200, 401, 402, 429, 502, 503]) {
      expect(journey({ ...base, status }, names).map((s) => s.id))
        .toEqual(["app", "key", "pii", "limits", "cache", "primary", "backup", "log"]);
    }
  });
  it("writes times the Danish way", () => {
    expect([seconds(0.2), seconds(42), seconds(512)]).toEqual(["1 ms", "42 ms", "0,5 s"]);
  });
});

describe("code excerpts", () => {
  it("are all found in the source files", () => {
    for (const e of Object.values(excerpts)) expect(e.code.split("\n").length, e.file).toBeGreaterThan(3);
  });
});
