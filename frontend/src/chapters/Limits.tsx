import { useEffect, useState } from "react";
import { refillBudget, type Reply } from "../api";
import { excerpts } from "../excerpts";
import { useRelay } from "../relay";
import { Chapter, Demo, kr, Meter, Quiz, Source, Term } from "../ui";

function RateDemo() {
  const { send, busy, state } = useRelay();
  const [replies, setReplies] = useState<Reply[]>([]);
  const [wait, setWait] = useState(0);
  const last = replies.at(-1);

  useEffect(() => {
    if (wait <= 0) return;
    const t = setTimeout(() => setWait(wait - 1), 1000);
    return () => clearTimeout(t);
  }, [wait]);

  async function go() {
    const r = await send("Hurtigt spørgsmål", { kind: "rate" });
    setReplies((all) => [...all, r].slice(-12));
    if (r.status === 429) setWait(Math.ceil(r.retryAfter));
  }

  return (
    <Demo title="Send for mange beskeder">
      <p>Denne nøgle må sende {state?.rpm ?? 5} beskeder i minuttet. Tryk mange gange i træk.</p>
      <div className="actions">
        <button className="primary" disabled={busy} onClick={go}>Send besked</button>
        <button disabled={busy} onClick={() => send("Hej", { badKey: true })}>Send med en forkert nøgle</button>
      </div>
      {replies.length > 0 && (
        <ol className="replies" aria-label="Svar fra relay">
          {replies.map((r, i) => (
            <li key={i} className={`reply reply-${r.status === 200 ? "primary" : "fail"}`}>
              <strong>{r.status === 200 ? "Sendt" : "Afvist"}</strong> {r.status}
            </li>
          ))}
        </ol>
      )}
      <p aria-live="polite">
        {last?.status === 429
          ? wait > 0
            ? `relay svarer "429", som betyder "for mange beskeder". Der er plads til én mere om ${wait} s.`
            : "Nu er der plads til én besked mere."
          : last?.error}
      </p>
    </Demo>
  );
}

function BudgetDemo() {
  const { send, busy, state, setState } = useRelay();
  const [last, setLast] = useState<Reply | null>(null);
  const b = state?.budget;
  // Show this round only: a refill adds a new allowance on top of what is spent.
  const spent = b ? Math.max(0, b.spent_dkk - (b.budget_dkk - b.start_dkk)) : 0;
  const warned = b !== undefined && spent >= 0.8 * b.start_dkk;

  return (
    <Demo title="Brug pengene op">
      <p>Dette team har {kr(b?.start_dkk ?? 5)} at gøre godt med. Priserne er sat kunstigt højt, så det går hurtigt.</p>
      {b && <Meter label="Brugt" value={spent} max={b.start_dkk} mark={0.8} text={`${kr(spent)} af ${kr(b.start_dkk)}`} />}
      <div className="actions">
        <button className="primary" disabled={busy}
          onClick={async () => setLast(await send("Skriv et digt om en omstillingsdame og hendes ledninger", { kind: "budget" }))}>
          Send dyr besked
        </button>
        <button disabled={busy} onClick={async () => { setState(await refillBudget()); setLast(null); }}>Fyld budgettet op</button>
      </div>
      <p aria-live="polite">
        {last?.status === 402 && `Stop. Budgettet er brugt, og relay svarer "402", som betyder "betaling kræves". AI'en blev ikke spurgt.`}
        {last?.status === 200 && (b && spent >= b.start_dkk
          ? "Beskeden gik igennem, men den brugte det sidste af budgettet. Den næste bliver stoppet."
          : warned
          ? "Beskeden gik igennem, men nu er over 80 % af budgettet brugt. Det næste svar får en advarsel med."
          : "Beskeden gik igennem.")}
        {last && ![200, 402].includes(last.status) && last.error}
      </p>
    </Demo>
  );
}

export function Limits() {
  return (
    <Chapter id="graenser" title="Alle har en nøgle, og hver nøgle har en grænse">
      <p>
        Ingen kommer igennem relay uden en <Term word="nøgle">også kaldet en API-nøgle. En lang, tilfældig tekst, der virker som et adgangskort</Term>.
        Nøglen hører til et team, og derfor ved relay altid, hvem der spørger, og hvem der skal betale. Så kan man sætte
        to slags grænser.
      </p>
      <p>
        Den første er fart. En app med en fejl kan komme til at sende tusind beskeder i sekundet. Den anden er penge:
        hvert team har et budget pr. måned i kroner.
      </p>
      <RateDemo />
      <BudgetDemo />
      <Source excerpt={excerpts.budget}>
        Tjekket sker, før AI'en bliver spurgt. <code>raise</code> betyder, at programmet stopper her og sender en fejl
        tilbage i stedet for at fortsætte.
      </Source>
      <Quiz question="Kan et team alligevel komme til at bruge lidt for meget?">
        Ja. Prisen kendes først, når svaret er færdigt. Den besked, der sprænger budgettet, er allerede i gang og får lov
        at blive færdig. Derfor kan måleren ovenfor ende lidt over grænsen.
      </Quiz>
    </Chapter>
  );
}
