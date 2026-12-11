import { Board } from "./Board";
import { Cache } from "./chapters/Cache";
import { Containers } from "./chapters/Containers";
import { Database } from "./chapters/Database";
import { Fallback } from "./chapters/Fallback";
import { Intro } from "./chapters/Intro";
import { Limits } from "./chapters/Limits";
import { Numbers } from "./chapters/Numbers";
import { Privacy } from "./chapters/Privacy";
import { RelayProvider, useRelay } from "./relay";

const CHAPTERS = [
  ["start", "Hvad er relay?"],
  ["nedbrud", "Når AI'en går ned"],
  ["hukommelse", "Samme spørgsmål to gange"],
  ["graenser", "Nøgler og penge"],
  ["persondata", "Persondata"],
  ["database", "Databasen"],
  ["docker", "Docker"],
  ["tal", "Hvad kan det holde til?"],
] as const;

function Offline() {
  const { offline } = useRelay();
  if (!offline) return null;
  return (
    <p className="offline" role="alert">
      Siden kan ikke få fat i relay. Skriv <code>docker compose ps</code> i terminalen og se, om containeren{" "}
      <code>relay</code> kører. Siden prøver selv igen hvert sekund.
    </p>
  );
}

export function App() {
  return (
    <RelayProvider>
      <header className="top">
        <a className="logo" href="#start">relay</a>
        <nav aria-label="Kapitler">
          {CHAPTERS.map(([id, label]) => <a key={id} href={`#${id}`}>{label}</a>)}
        </nav>
      </header>
      <Offline />
      <div className="page">
        <main>
          <Intro />
          <Fallback />
          <Cache />
          <Limits />
          <Privacy />
          <Database />
          <Containers />
          <Numbers />
        </main>
        <Board />
      </div>
    </RelayProvider>
  );
}
