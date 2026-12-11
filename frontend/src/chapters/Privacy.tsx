import { useState } from "react";
import type { Reply } from "../api";
import { excerpts } from "../excerpts";
import { useRelay } from "../relay";
import { Chapter, Demo, Quiz, Source } from "../ui";

const EXAMPLE = "Hej, jeg hedder Mette. Mit CPR-nummer er 010203-4321, og I kan skrive til mette@example.dk.";

/** Marks placeholders such as [CPR_1]. */
function Marked({ text }: { text: string }) {
  return <>{text.split(/(\[[A-ZÆØÅ]+_\d+\])/).map((p, i) => (i % 2 ? <mark key={i}>{p}</mark> : p))}</>;
}

export function Privacy() {
  const { send, busy } = useRelay();
  const [text, setText] = useState(EXAMPLE);
  const [result, setResult] = useState<{ wrote: string; saw: string; got: string } | null>(null);
  const [leak, setLeak] = useState<Reply | null>(null);

  async function go() {
    const r = await send(text);
    setResult({ wrote: text, saw: String(r.row?.prompt_masked ?? ""), got: r.status === 200 ? r.answer : r.error });
  }

  return (
    <Chapter id="persondata" title="Persondata bliver hjemme">
      <p>
        Folk skriver private ting til en chatbot, også når de ikke bør. relay leder efter CPR-numre, mailadresser,
        telefonnumre og betalingskort og bytter dem ud med et mærke, før beskeden sendes videre. Når svaret kommer,
        sætter relay de rigtige oplysninger ind igen. AI'en ser dem aldrig, og de bliver heller ikke skrevet ned i
        databasen.
      </p>
      <Demo title="Send et opdigtet CPR-nummer">
        <label htmlFor="pii">Besked</label>
        <textarea id="pii" rows={3} value={text} maxLength={400} onChange={(e) => setText(e.target.value)} />
        <div className="actions">
          <button className="primary" disabled={busy || !text.trim()} onClick={go}>Send besked</button>
        </div>
        {result && (
          <dl className="views">
            <div><dt>Det skrev du</dt><dd>{result.wrote}</dd></div>
            <div className="views-outside"><dt>Det fik AI'en og databasen</dt><dd><Marked text={result.saw} /></dd></div>
            <div><dt>Det fik du tilbage</dt><dd>{result.got}</dd></div>
          </dl>
        )}
      </Demo>
      <p>
        Læg mærke til, at navnet slap igennem. relay genkender kun ting med en fast form, og et navn kan se ud på alle
        mulige måder. Det er en rigtig mangel, ikke en del af demoen.
      </p>
      <Demo title="Når AI'en selv siger for meget">
        <p>relay læser også svaret. Denne falske AI svarer altid med et CPR-nummer.</p>
        <div className="actions">
          <button className="primary" disabled={busy} onClick={async () => setLeak(await send("Hvad ved du om kunden?", { model: "leak" }))}>
            Spørg den løsmundede AI
          </button>
        </div>
        {leak && <p className="answer" aria-live="polite"><strong>{leak.status === 200 ? leak.answer.trim() : leak.error}</strong></p>}
      </Demo>
      <Source excerpt={excerpts.mask}>
        Det her er det første, der sker, efter nøglen er tjekket. Derfor kan ingen af de senere trin komme til at gemme
        eller sende de rigtige oplysninger.
      </Source>
      <Quiz question="Hvorfor bytte om til [CPR_1] i stedet for bare at slette nummeret?">
        Så kan AI'en stadig se, at der står et CPR-nummer, og skrive en fornuftig sætning om det. Og relay ved, hvor det
        rigtige nummer skal sættes ind igen bagefter.
      </Quiz>
    </Chapter>
  );
}
