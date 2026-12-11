// Turns the gateway's answer into what each station on the board did.
// Only facts from the response are used: status code and x-relay-* headers.

import type { Reply } from "./api";

export type StationId = "app" | "key" | "pii" | "limits" | "cache" | "primary" | "backup" | "log";
export type Lamp = "idle" | "ok" | "fail" | "skipped";
export interface Stop {
  id: StationId;
  lamp: Lamp;
  text: string;
}

export const seconds = (ms: number) =>
  ms < 100 ? `${Math.max(1, Math.round(ms))} ms` : `${(ms / 1000).toFixed(1).replace(".", ",")} s`;

const times = (n: number) => (n === 1 ? "1 gang" : `${n} gange`);

const WHY: Record<string, string> = {
  "error:connection": "svarede ikke",
  "error:timeout": "hang, til relay gav op",
};

type Names = { primary: string; backup: string };

function providerStop(id: "primary" | "backup", names: Names, r: Reply): Stop {
  const name = names[id];
  const mine = r.path.filter((p) => p.provider === name);
  if (mine.some((p) => p.outcome === "ok")) return { id, lamp: "ok", text: "Svarede på beskeden" };
  const failed = mine.filter((p) => p.outcome.startsWith("error"));
  if (failed.length) {
    return { id, lamp: "fail", text: `Prøvet ${times(failed.length)}: ${WHY[failed[0]!.outcome] ?? "fejlede"}` };
  }
  if (mine.length) return { id, lamp: "skipped", text: "Sprunget over, sikringen er slået fra" };
  // The talkative AI in the privacy chapter is neither of the two.
  if (id === "primary" && r.path.some((p) => p.outcome === "ok" && p.provider !== names.backup)) {
    return { id, lamp: "ok", text: "Den løsmundede AI svarede" };
  }
  return { id, lamp: "idle", text: "Blev ikke spurgt" };
}

export function journey(r: Reply, names: Names): Stop[] {
  const cacheMiss = r.askedCache ? "Svaret fandtes ikke i forvejen" : "Sprunget over i denne demo";
  const idle = (id: StationId, text = "Nåede aldrig hertil"): Stop => ({ id, lamp: "idle", text });
  const ok = (id: StationId, text: string): Stop => ({ id, lamp: "ok", text });
  const ids: StationId[] = ["key", "pii", "limits", "cache", "primary", "backup", "log"];

  if (r.status === 0) return [{ id: "app", lamp: "fail", text: r.error }, ...ids.map((id) => idle(id))];
  if (r.status === 401) {
    return [
      { id: "app", lamp: "fail", text: "Fik afslag" },
      { id: "key", lamp: "fail", text: "Nøglen er ukendt" },
      ...ids.slice(1).map((id) => idle(id)),
    ];
  }

  const stops: Stop[] = [ok("key", "Nøglen er i orden")];
  // A rejected request carries no masking count, so don't claim one.
  const masked = r.masked === 0 ? "Fandt ingen persondata" : `Skjulte ${r.masked} ${r.masked === 1 ? "oplysning" : "oplysninger"}`;

  if (r.status === 429 || r.status === 402) {
    const text = r.status === 429 ? "For mange beskeder på kort tid" : "Budgettet er brugt op";
    return [
      { id: "app", lamp: "fail", text: "Fik afslag" },
      ...stops,
      ok("pii", "Tjekket for persondata"),
      { id: "limits", lamp: "fail", text },
      idle("cache"), idle("primary"), idle("backup"),
      ok("log", "Afslaget er skrevet ned"),
    ];
  }

  if (r.status !== 200) {
    const bothTried = r.status >= 500;
    const text = bothTried ? "Kunne ikke svare" : "Nåede aldrig hertil";
    return [
      { id: "app", lamp: "fail", text: "Fik en fejl" },
      ...stops,
      ok("pii", "Tjekket for persondata"),
      ok("limits", "Inden for grænserne"),
      ok("cache", cacheMiss),
      { id: "primary", lamp: bothTried ? "fail" : "idle", text },
      { id: "backup", lamp: bothTried ? "fail" : "idle", text },
      ok("log", "Fejlen er skrevet ned"),
    ];
  }

  const blocked = r.guardrail.startsWith("block");
  return [
    ok("app", blocked ? "Fik en besked om, at svaret er stoppet" : `Fik svar efter ${seconds(r.ms)}`),
    ...stops,
    ok("pii", blocked ? "Stoppede AI'ens svar" : masked),
    ok("limits", "Inden for grænserne"),
    ok("cache", r.cache ? "Svaret lå klar her" : cacheMiss),
    providerStop("primary", names, r),
    providerStop("backup", names, r),
    ok("log", "Beskeden er skrevet ned"),
  ];
}
