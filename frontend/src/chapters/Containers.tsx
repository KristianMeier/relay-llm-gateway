import { excerpts } from "../excerpts";
import { Chapter, Quiz, Source, Term } from "../ui";

const CORE: [string, string][] = [
  ["web", "Siden her. nginx sender filerne til din browser og stiller beskeder videre til relay."],
  ["relay", "Selve programmet, skrevet i Python. Alle trin på bordet styres herfra."],
  ["postgres", "Databasen. Den eneste, hvis data skal overleve en genstart."],
  ["redis", "Hurtig hukommelse: gemte svar, fartgrænser og en løbende sum af forbruget."],
];
const EXTRA: [string, string][] = [
  ["prometheus", "Henter tal fra relay med få sekunders mellemrum og gemmer dem."],
  ["grafana", "Tegner grafer af tallene fra Prometheus."],
  ["jaeger", "Viser, hvor tiden gik for en enkelt besked, trin for trin."],
  ["demo", "Leger kunder: sender beskeder hele tiden, så der er noget at se i graferne."],
];
const COMMANDS: [string, string][] = [
  ["docker compose up -d --build", "Bygger det, der er ændret, og starter det hele. -d betyder, at det kører i baggrunden."],
  ["docker compose ps", "Viser, hvilke containere der kører, og om de er raske."],
  ["docker compose logs -f relay", "Viser, hvad relay skriver lige nu. Stop med Ctrl+C."],
  ['docker compose exec postgres psql -U relay -c "SELECT count(*) FROM calls"', "Stiller et spørgsmål direkte til databasen."],
  ["docker compose down", "Stopper og fjerner containerne. Databasens indhold bliver liggende."],
  ["docker compose down -v", "Som ovenfor, men sletter også databasens indhold. Det kan ikke fortrydes."],
];

const List = ({ items }: { items: [string, string][] }) => (
  <dl className="containers">
    {items.map(([name, text]) => <div key={name}><dt>{name}</dt><dd>{text}</dd></div>)}
  </dl>
);

export function Containers() {
  return (
    <Chapter id="docker" title="Docker starter det hele på én gang">
      <p>
        Projektet består af otte programmer. Uden Docker skulle du installere Python, en database og resten i de rigtige
        versioner og starte dem i den rigtige rækkefølge. Med Docker ligger hvert program i sin egen{" "}
        <Term word="container">en lukket kasse med et program og alt, det skal bruge. Den kører ens på alle computere</Term>,
        og filen <code>docker-compose.yml</code> beskriver, hvilke kasser der skal være, og hvordan de hænger sammen.
      </p>
      <h3>Det, projektet ikke kan undvære</h3>
      <List items={CORE} />
      <h3>Det, der hjælper dig med at holde øje</h3>
      <List items={EXTRA} />
      <p>
        Containerne finder hinanden på navnet. relay skriver bare til adressen <code>postgres</code>, og Docker sørger
        for, at det er databasen, der svarer. Udefra kan man ikke nå databasen.
      </p>
      <p>
        En container kan slettes og laves igen når som helst. Derfor ligger databasens filer uden for den, i et{" "}
        <Term word="volume">en mappe, som Docker passer på, og som bliver liggende, når containeren forsvinder</Term>.
      </p>
      <h3>De kommandoer, du får brug for</h3>
      <dl className="commands">
        {COMMANDS.map(([c, text]) => <div key={c}><dt><code>{c}</code></dt><dd>{text}</dd></div>)}
      </dl>
      <Source excerpt={excerpts.compose}>
        Sådan er databasen beskrevet. <code>image</code> er den færdige pakke, der hentes fra nettet, og{" "}
        <code>healthcheck</code> er det spørgsmål, Docker stiller for at se, om den er klar. relay venter med at starte,
        til svaret er ja.
      </Source>
      <Quiz question="Hvorfor ligger databasen og relay ikke i samme container?">
        Så kan de opdateres, genstartes og flyttes hver for sig. Man kan bygge relay om ti gange på en dag, uden at
        databasen mærker det.
      </Quiz>
    </Chapter>
  );
}
