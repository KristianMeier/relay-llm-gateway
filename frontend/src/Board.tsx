// The switchboard: one row per station, and a cord that follows the route
// the last message really took.

import { useState } from "react";
import { journey, type StationId, type Stop } from "./journey";
import { useRelay } from "./relay";

const STATIONS: { id: StationId; name: string; does: string }[] = [
  { id: "app", name: "Din app", does: "Sender en besked og venter på svar" },
  { id: "key", name: "Nøgle", does: "Hvem spørger?" },
  { id: "pii", name: "Persondata", does: "Skjuler CPR, mail, telefon og kort" },
  { id: "limits", name: "Grænser og budget", does: "Er der plads og penge til mere?" },
  { id: "cache", name: "Hukommelse", does: "Er der svaret på det samme lige før?" },
  { id: "primary", name: "Primær AI", does: "Bliver spurgt først" },
  { id: "backup", name: "Backup-AI", does: "Tager over, når den primære fejler" },
  { id: "log", name: "Database", does: "Skriver ned, hvad der skete" },
];

const ROW = 64;
const MAIN = 30;
const SIDE = 66;
const y = (id: StationId) => STATIONS.findIndex((s) => s.id === id) * ROW + ROW / 2;
const x = (id: StationId) => (id === "primary" || id === "backup" ? SIDE : MAIN);

const down = (from: StationId, to: StationId) => `M${MAIN} ${y(from)} V${y(to)}`;
function curve(from: StationId, to: StationId) {
  const mid = (y(from) + y(to)) / 2;
  return `M${x(from)} ${y(from)} C${x(from)} ${mid} ${x(to)} ${mid} ${x(to)} ${y(to)}`;
}

function cords(stops: Stop[]): { d: string; kind: "live" | "dead" | "note" }[] {
  const lamp = Object.fromEntries(stops.map((s) => [s.id, s.lamp])) as Record<StationId, Stop["lamp"]>;
  const through = (["key", "pii", "limits", "cache"] as StationId[]).filter((id) => lamp[id] !== "idle");
  const end = through.at(-1);
  if (!end) return [];
  const out: ReturnType<typeof cords> = [{ d: down("app", end), kind: "live" }];
  for (const id of ["primary", "backup"] as const) {
    if (lamp[id] === "fail") out.push({ d: curve("cache", id), kind: "dead" });
    if (lamp[id] === "ok") out.push({ d: curve("cache", id), kind: "live" }, { d: curve(id, "log"), kind: "live" });
  }
  if (lamp.log === "ok" && lamp.primary !== "ok" && lamp.backup !== "ok") out.push({ d: down(end, "log"), kind: "note" });
  return out;
}

const LAMP_WORD = { idle: "", ok: "i orden", fail: "fejl", skipped: "sprunget over" };

export function Board() {
  const { last, busy, state, offline } = useRelay();
  const [open, setOpen] = useState(false);
  const names = { primary: state?.providers.primary.name ?? "learn", backup: state?.providers.backup.name ?? "learn-backup" };
  const stops = last && !busy ? journey(last, names) : null;
  const app = stops?.[0];
  const summary = offline ? "relay svarer ikke" : busy ? "Beskeden er på vej" : (app?.text ?? "Send en besked for at se dens vej");

  return (
    <aside className={`board ${open ? "board-open" : ""}`} aria-label="Beskedens vej gennem relay">
      <button className="board-toggle" onClick={() => setOpen(!open)} aria-expanded={open}>
        <span className={`lamp lamp-${busy ? "busy" : (app?.lamp ?? "idle")}`} aria-hidden />
        <span>{summary}</span>
        <span className="board-toggle-hint">{open ? "Skjul bordet" : "Vis bordet"}</span>
      </button>
      <div className="board-body">
        <h2>Omstillingsbordet</h2>
        <p className="board-caption" aria-live="polite">
          {offline ? "relay svarer ikke. Kører containeren?" : busy ? "Beskeden er på vej …" : last ? `”${last.question}”` : "Her følger du din besked."}
        </p>
        <div className="board-rows" style={{ height: ROW * STATIONS.length }}>
          <svg width={SIDE + 24} height={ROW * STATIONS.length} aria-hidden>
            {stops && cords(stops).map((c, i) => (
              <path key={`${c.d}-${last?.ms}`} className={`cord cord-${c.kind}`} d={c.d} pathLength={1}
                style={{ animationDelay: `${Math.min(i, 3) * 160}ms` }} />
            ))}
          </svg>
          <ol>
            {STATIONS.map((s, i) => {
              const stop = stops?.[i];
              const lamp = busy && s.id === "app" ? "busy" : (stop?.lamp ?? "idle");
              return (
                <li key={s.id} style={{ height: ROW, paddingLeft: x(s.id) + 26 }} className={`stop stop-${lamp}`}>
                  <span className={`lamp lamp-${lamp}`} style={{ left: x(s.id) }} aria-hidden />
                  <strong>{s.name}</strong>
                  <span>{stop?.text ?? s.does}</span>
                  {stop && LAMP_WORD[stop.lamp] && <span className="sr-only">({LAMP_WORD[stop.lamp]})</span>}
                </li>
              );
            })}
          </ol>
        </div>
      </div>
    </aside>
  );
}
