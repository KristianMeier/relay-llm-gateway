import { excerpts } from "../excerpts";
import { Chapter, Quiz, Source, Term } from "../ui";

const CORE: [string, string][] = [
  ["web", "Siden her. nginx sender filerne til din browser og stiller beskeder videre til relay."],
  ["relay", "Selve programmet, skrevet i Python. Alle trin på bordet styres herfra, og det er også relay, der skriver i databasen."],
  ["redis", "Hurtig hukommelse: gemte svar, fartgrænser og en løbende sum af forbruget."],
];
const EXTRA: [string, string][] = [
  ["prometheus", "Henter tal fra relay med få sekunders mellemrum og gemmer dem."],
  ["grafana", "Tegner grafer af tallene fra Prometheus."],
  ["jaeger", "Viser, hvor tiden gik for en enkelt besked, trin for trin."],
  ["demo", "Leger kunder i 10 minutter, så der er noget at se i graferne. Den starter kun, når du beder om det."],
];
const COMMANDS: [string, string][] = [
  ["docker compose up -d --build", "Bygger det, der er ændret, og starter det hele. -d betyder, at det kører i baggrunden."],
  ["docker compose ps", "Viser, hvilke containere der kører, og om de er raske."],
  ["docker compose logs -f relay", "Viser, hvad relay skriver lige nu. Stop med Ctrl+C."],
  ["docker compose --profile demo up -d", "Starter også de legede kunder."],
  ['docker compose exec relay python -m sqlite3 data/relay.db "SELECT count(*) FROM calls"', "Stiller et spørgsmål direkte til databasen."],
  ["docker compose down", "Stopper og fjerner containerne. Databasen er en fil i projektmappen, så den bliver liggende."],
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
        Projektet består af syv programmer. Uden Docker skulle du installere Python, Redis og resten i de rigtige
        versioner og starte dem i den rigtige rækkefølge. Med Docker ligger hvert program i sin egen{" "}
        <Term word="container">en lukket kasse med et program og alt, det skal bruge. Den kører ens på alle computere</Term>,
        og filen <code>docker-compose.yml</code> beskriver, hvilke kasser der skal være, og hvordan de hænger sammen.
      </p>
      <h3>Det, projektet ikke kan undvære</h3>
      <List items={CORE} />
      <h3>Det, der hjælper dig med at holde øje</h3>
      <List items={EXTRA} />
      <p>
        Containerne finder hinanden på navnet. relay skriver bare til adressen <code>redis</code>, og Docker sørger
        for, at det er Redis, der svarer. Udefra kan man ikke nå Redis.
      </p>
      <p>
        En container kan slettes og laves igen når som helst. Derfor ligger databasen uden for Docker, som filen{" "}
        <code>data/relay.db</code> i projektmappen. relay får lov at bruge mappen gennem et{" "}
        <Term word="volume">en mappe uden for containeren, som containeren kan læse og skrive i</Term>. Du kan slette
        alt i Docker uden at miste noget.
      </p>
      <h3>De kommandoer, du får brug for</h3>
      <dl className="commands">
        {COMMANDS.map(([c, text]) => <div key={c}><dt><code>{c}</code></dt><dd>{text}</dd></div>)}
      </dl>
      <Source excerpt={excerpts.compose}>
        Sådan er relay beskrevet. <code>build: .</code> betyder, at pakken bygges af koden i mappen. Under{" "}
        <code>environment</code> står indstillingerne, og den sidste linje giver adgang til mappen <code>data</code>.
      </Source>
      <Quiz question="Hvorfor ligger databasen ikke inde i relays container?">
        Når du bygger relay om, bliver den gamle container smidt væk med alt, hvad der er i den. Filen ligger udenfor, så
        den nye container kan bare læse videre i den.
      </Quiz>
    </Chapter>
  );
}
