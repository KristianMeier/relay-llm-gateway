import { useState, type FormEvent } from "react";
import type { Reply } from "../api";
import { seconds } from "../journey";
import { useRelay } from "../relay";
import { Term } from "../ui";

export function Intro() {
  const { send, busy } = useRelay();
  const [text, setText] = useState("Hvad tid åbner biblioteket?");
  const [reply, setReply] = useState<Reply | null>(null);

  async function submit(e: FormEvent) {
    e.preventDefault();
    if (text.trim()) setReply(await send(text.trim()));
  }

  return (
    <section id="start" className="intro">
      <h1>Et omstillingsbord mellem din app og AI'en</h1>
      <p className="lead">
        Når en app bruger AI, sender den en besked til en tjeneste som Claude eller ChatGPT og får et svar tilbage.
        relay sidder imellem, ligesom omstillingen på en gammel telefoncentral. Alle beskeder går igennem relay,
        som sørger for, at de når frem, ikke bliver for dyre og ikke røber persondata.
      </p>
      <form className="ask" onSubmit={submit}>
        <label htmlFor="first">Skriv en besked, og følg den på bordet</label>
        <div className="ask-row">
          <input id="first" value={text} onChange={(e) => setText(e.target.value)} maxLength={300} />
          <button className="primary" disabled={busy}>Send besked</button>
        </div>
      </form>
      {reply && (
        <p className="answer" aria-live="polite">
          {reply.status === 200 ? <><strong>{reply.answer}</strong><br />Svaret tog {seconds(reply.ms)}.</> : reply.error}
        </p>
      )}
      <p>
        AI'en på denne side er falsk. Den siger bare "Echo" og gentager, hvad den fik. Det koster ingenting, og du kan
        se præcis, hvad der nåede frem til den. Resten er det rigtige program, der kører i{" "}
        <Term word="Docker">et program, der kører andre programmer i hver sin lukkede kasse. Det får sit eget kapitel</Term>{" "}
        på din computer.
      </p>
      <h2>Hvorfor ikke bare ringe direkte til AI'en?</h2>
      <p>Det kan man godt. Men så skal hver eneste app selv løse de samme fire problemer:</p>
      <ul className="problems">
        <li><a href="#nedbrud">AI-tjenesten går ned.</a> Så går appen også ned.</li>
        <li><a href="#hukommelse">Mange spørger om det samme.</a> Man betaler for det samme svar hver gang.</li>
        <li><a href="#graenser">Ingen holder øje med regningen.</a> En fejl i én app kan bruge hele månedens penge på en nat.</li>
        <li><a href="#persondata">Folk skriver CPR-numre i beskeden.</a> Så er de sendt ud af huset.</li>
      </ul>
      <p>
        relay løser dem ét sted. Apps taler med relay på samme måde, som de ville tale med OpenAI's{" "}
        <Term word="API">en fast aftale om, hvordan to programmer taler sammen: hvilken adresse man skriver til, og hvad beskeden skal indeholde</Term>,
        så man skal kun ændre en adresse og en nøgle for at skifte.
      </p>
    </section>
  );
}
