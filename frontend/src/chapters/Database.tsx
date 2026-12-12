import { useState } from "react";
import type { Cell, TableName } from "../api";
import { excerpts } from "../excerpts";
import { useRelay } from "../relay";
import { Chapter, Choice, Demo, Quiz, Source, Term } from "../ui";

const TABLES: [TableName, string][] = [["calls", "calls"], ["api_keys", "api_keys"], ["teams", "teams"]];
const ABOUT: Record<TableName, string> = {
  calls: "Én række for hver besked, nyeste øverst. Her står, hvem der svarede, hvad det kostede, og den maskerede tekst. Selve svaret bliver ikke gemt. Klokkeslæt er i UTC, én time efter dansk vintertid.",
  api_keys: "Én række for hver nøgle. Selve nøglen står her ikke, kun de første tegn og et fingeraftryk (hash).",
  teams: "Én række for hvert team med navn og budget.",
};

function show(v: Cell | undefined): string {
  if (v === null || v === undefined) return "NULL";
  if (typeof v === "number" && !Number.isInteger(v)) return String(Math.round(v * 1000) / 1000);
  return String(v).replace(/^(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d)\.\d+.*$/, "$1");
}

export function Database() {
  const { db, refresh } = useRelay();
  const [name, setName] = useState<TableName>("calls");
  const table = db?.tables[name];
  const columns = Object.keys(table?.rows[0] ?? {});

  return (
    <Chapter id="database" title="Databasen husker, hvad der skete">
      <p>
        Når du slukker et program, glemmer det alt, hvad det havde i hukommelsen. Det, der skal huskes, ligger i en{" "}
        <Term word="database">data på disken, der er ordnet, så man kan stille spørgsmål om dem</Term>. relay bruger
        SQLite, som er gratis og meget udbredt. Hele databasen er én fil, <code>data/relay.db</code>. Den følger med
        projektet i Git, så du har den samme database på alle dine computere. Data ligger i tre tabeller, der ligner
        regneark:
      </p>
      <div className="schema">
        <div><strong>teams</strong><span>id</span><span>name</span><span>monthly_budget_dkk</span></div>
        <p>Ét team har mange nøgler og mange beskeder</p>
        <div><strong>api_keys</strong><span>id</span><span className="fk">team_id</span><span>key_hash</span></div>
        <div><strong>calls</strong><span>id</span><span className="fk">team_id</span><span>cost_dkk</span></div>
      </div>
      <p>
        Kolonnen <code>team_id</code> binder dem sammen. Står der 3 i <code>calls.team_id</code>, hører beskeden til det
        team, der har 3 i <code>teams.id</code>. Så skal teamets navn kun stå ét sted.
      </p>
      <Demo title="Kig ned i databasen">
        <p>Her er rækkerne fra de beskeder, der er sendt fra denne side. Andre teams bliver ikke vist.</p>
        <Choice legend="Tabel" value={name} options={TABLES} onChange={setName} />
        <p>{ABOUT[name]}</p>
        <div className="table-scroll" tabIndex={0} role="region" aria-label={`Rækker i ${name}`}>
          <table>
            <thead><tr>{columns.map((c) => <th key={c} scope="col">{c}</th>)}</tr></thead>
            <tbody>
              {table?.rows.map((row, i) => (
                <tr key={String(row.id ?? i)}>
                  {columns.map((c) => {
                    const v = show(row[c]);
                    return <td key={c} title={v} className={v === "NULL" ? "null" : typeof row[c] === "number" ? "number" : ""}>{v}</td>;
                  })}
                </tr>
              ))}
            </tbody>
          </table>
          {table && table.rows.length === 0 && <p>Ingen rækker endnu. Send en besked i et af kapitlerne ovenfor.</p>}
        </div>
        <div className="actions"><button onClick={() => refresh()}>Hent igen</button></div>
        <p>
          Rækkerne blev hentet med dette stykke{" "}
          <Term word="SQL">det sprog, man spørger databaser på. Læs det næsten som engelsk: vælg disse kolonner fra denne tabel, hvor noget gælder</Term>:
        </p>
        <pre tabIndex={0}><code>{table?.sql}</code></pre>
      </Demo>
      <Source excerpt={excerpts.table}>
        Tabellerne er beskrevet som Python-klasser. Biblioteket SQLAlchemy laver dem om til rigtige tabeller, første gang
        relay starter.
      </Source>
      <Quiz question="Hvorfor gemmer relay ikke selve nøglen?">
        Hvis nogen stjæler databasen, kan de ikke bruge fingeraftrykkene til noget, for man kan ikke regne baglæns til
        nøglen. Når en app viser sin nøgle, laver relay et nyt fingeraftryk og ser, om det findes i tabellen.
      </Quiz>
    </Chapter>
  );
}
