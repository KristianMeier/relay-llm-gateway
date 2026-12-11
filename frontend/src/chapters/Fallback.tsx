import { useState } from "react";
import { setMode, type Mode, type ProviderState, type Reply } from "../api";
import { excerpts } from "../excerpts";
import { seconds } from "../journey";
import { useRelay } from "../relay";
import { Chapter, Choice, Demo, Quiz, Source, Term } from "../ui";

const MODES: [Mode, string][] = [["ok", "Virker"], ["down", "Slukket"], ["hang", "Hænger"]];

function who(r: Reply, primary: string): { label: string; kind: string } {
  const by = r.path.find((p) => p.outcome === "ok")?.provider;
  if (!by) return { label: "Fejl", kind: "fail" };
  return by === primary ? { label: "Primær", kind: "primary" } : { label: "Backup", kind: "backup" };
}

function fuse(p: ProviderState): string {
  if (p.breaker === "open") return `Slået fra. relay prøver igen om ${Math.ceil(p.retry_in_s)} s.`;
  if (p.breaker === "half_open") return "Klar til en prøve. Den næste besked får lov at teste, om den virker igen.";
  return p.failures ? `Slået til. ${p.failures} af ${p.threshold} fejl i træk.` : "Slået til. Ingen fejl.";
}

export function Fallback() {
  const { send, busy, state, setState } = useRelay();
  const [replies, setReplies] = useState<Reply[]>([]);
  const primary = state?.providers.primary;
  const backup = state?.providers.backup;

  async function fire(n: number) {
    setReplies([]);
    for (let i = 1; i <= n; i++) {
      const r = await send(n === 1 ? "Er der nogen?" : `Er der nogen? Besked ${i}`);
      setReplies((all) => [...all, r]);
    }
  }
  const change = (role: "primary" | "backup") => async (mode: Mode) => setState(await setMode(role, mode));

  return (
    <Chapter id="nedbrud" title="Når AI'en går ned, svarer en anden">
      <p>
        relay kender mere end én AI-tjeneste. Den spørger altid den primære først. Får den ikke svar, prøver den en gang
        til, og hjælper det ikke, spørger den en backup. Appen mærker kun, at svaret tager lidt længere tid.
      </p>
      <p>
        Det ville være spild af tid at blive ved med at ringe til en tjeneste, der er nede. Derfor har hver tjeneste en
        sikring, som i en eltavle. På engelsk hedder den en{" "}
        <Term word="circuit breaker">et fast mønster i programmering: efter nok fejl i træk holder man op med at prøve i et stykke tid</Term>.
        Efter {primary?.threshold ?? 5} fejl i træk slår den fra, og beskederne går direkte til backuppen. Efter 15
        sekunder får én besked lov at prøve, om tjenesten virker igen.
      </p>
      <Demo title="Sluk for en AI-tjeneste">
        <ol className="steps">
          <li>Sæt den primære til "Hænger": den tager imod, men svarer aldrig.</li>
          <li>Send 10 beskeder. De første er langsomme. Hvornår bliver de hurtige? Er en af de sidste langsom igen,
            var det den, der fik lov at prøve den primære.</li>
          <li>Sæt den til "Virker" igen, vent til sikringen er klar, og send én besked.</li>
        </ol>
        <div className="providers">
          {([["primary", "Primær AI", primary], ["backup", "Backup-AI", backup]] as const).map(([role, name, p]) => (
            <div key={role}>
              <Choice legend={name} value={p?.mode ?? "ok"} options={MODES} onChange={change(role)} />
              <p className="fuse"><strong>Sikring:</strong> {p ? fuse(p) : "Henter …"}</p>
            </div>
          ))}
        </div>
        <div className="actions">
          <button className="primary" disabled={busy} onClick={() => fire(1)}>Send én besked</button>
          <button disabled={busy} onClick={() => fire(10)}>Send 10 på stribe</button>
        </div>
        {replies.length > 0 && (
          <ol className="replies" aria-label="Hvem svarede">
            {replies.map((r, i) => {
              const w = who(r, primary?.name ?? "learn");
              return <li key={i} className={`reply reply-${w.kind}`}><strong>{w.label}</strong> {seconds(r.ms)}</li>;
            })}
          </ol>
        )}
      </Demo>
      <Source excerpt={excerpts.breaker}>
        Sikringen er ikke stor. Hver fejl tæller op, og når der er nok, skifter den til <code>OPEN</code>, altså slået fra.
      </Source>
      <Quiz question="Hvad sker der, hvis begge tjenester er slukket?">
        Så er der ingen at stille om til, og appen får en fejl. Prøv det ovenfor. Backup beskytter kun, hvis de to
        tjenester ikke går ned af samme grund, så det er en god idé at vælge to forskellige firmaer.
      </Quiz>
    </Chapter>
  );
}
