import { useState } from "react";
import type { Reply } from "../api";
import { excerpts } from "../excerpts";
import { seconds } from "../journey";
import { useRelay } from "../relay";
import { Chapter, Demo, kr, Quiz, Source, Term } from "../ui";

export function Cache() {
  const { send, busy } = useRelay();
  const [text, setText] = useState("Hvordan nulstiller jeg min adgangskode?");
  const [log, setLog] = useState<Reply[]>([]);
  const slowest = Math.max(...log.map((r) => r.ms), 1);

  async function go() {
    const reply = await send(text, { useCache: true });
    setLog((all) => [...all, reply].slice(-6));
  }

  return (
    <Chapter id="hukommelse" title="Samme spørgsmål to gange koster kun én gang">
      <p>
        AI-tjenester tager betaling for hvert svar. Hvis hundrede kunder stiller det samme spørgsmål, er der ingen grund
        til at betale hundrede gange. relay gemmer derfor svaret et stykke tid i en{" "}
        <Term word="cache">udtales "kash". Et hurtigt lager til ting, man nok får brug for igen om lidt</Term>. Den ligger
        i programmet Redis, som holder alt i arbejdshukommelsen og derfor svarer på få millisekunder.
      </p>
      <Demo title="Stil det samme spørgsmål flere gange">
        <div className="ask-row">
          <input aria-label="Spørgsmål" value={text} onChange={(e) => setText(e.target.value)} maxLength={300} />
          <button className="primary" disabled={busy || !text.trim()} onClick={go}>Stil spørgsmålet</button>
        </div>
        {log.length > 0 && (
          <ol className="bars">
            {log.map((reply, i) => (
              <li key={i}>
                <span className="bars-label">
                  {reply.status !== 200 ? reply.error : reply.cache ? "Fra hukommelsen" : "AI'en blev spurgt"}
                  {typeof reply.row?.cost_dkk === "number" && `, ${kr(reply.row.cost_dkk)}`}
                </span>
                <span className="bars-track">
                  <span className={`bar ${reply.cache ? "bar-cache" : "bar-ai"}`} style={{ width: `${(reply.ms / slowest) * 78}%` }} />
                  <span>{seconds(reply.ms)}</span>
                </span>
              </li>
            ))}
          </ol>
        )}
        <p>Prøv bagefter at ændre ét ord, eller kun et mellemrum. Priserne er opdigtede. Her bliver svaret gemt i 2 minutter.</p>
      </Demo>
      <p>
        Hvert team har sin egen hukommelse, så ét team aldrig får et svar, der var lavet til et andet. relay kan også
        genkende spørgsmål, der betyder det samme, men er formuleret anderledes. Det er slået fra i denne demo, fordi det
        kræver en ekstra sprogmodel. Det skal bruges forsigtigt: i testen lignede "hårdkogt æg" og "blødkogt æg" hinanden
        så meget, at grænsen måtte sættes højt.
      </p>
      <Source excerpt={excerpts.cache}>
        relay laver beskeden om til et fingeraftryk (en hash). Ens beskeder giver altid ens fingeraftryk, så det er nemt
        at slå op, om svaret findes. Ekstra mellemrum bliver fjernet først.
      </Source>
      <Quiz question="Hvornår er det en dårlig idé at gemme svaret?">
        Når svaret afhænger af, hvornår man spørger. "Hvad er klokken?" eller "Er varen på lager?" skal have et nyt svar
        hver gang. Derfor kan en app bede relay om at lade være.
      </Quiz>
    </Chapter>
  );
}
