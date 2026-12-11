import { useEffect, useState } from "react";
import results from "../../../docs/load-test.json";
import { Chapter, num, Term } from "../ui";

interface Ports { relay: string; grafana: string; jaeger: string }

export function Numbers() {
  const [ports, setPorts] = useState<Ports>({ relay: "8000", grafana: "3000", jaeger: "16686" });
  useEffect(() => {
    fetch("/ports.json").then((r) => (r.ok ? r.json() : Promise.reject())).then(setPorts).catch(() => {});
  }, []);
  const { overhead, capacity } = results;

  return (
    <Chapter id="tal" title="Hvad kan det holde til?">
      <p>
        Alle beskeder skal igennem relay, så relay må ikke selv blive problemet. Derfor er det målt med en{" "}
        <Term word="load test">et program, der sender mange beskeder på en gang og måler, hvad der sker</Term>: ét relay
        på en almindelig bærbar og en falsk AI, der svarer på {num(overhead.upstream_ms)} ms.
      </p>
      <dl className="results">
        <div>
          <dt>Ekstra ventetid pr. besked</dt>
          <dd>
            <strong>{num(overhead.gateway.p50 - overhead.direct.p50, 1)} ms</strong> for den typiske besked og{" "}
            {num(overhead.gateway.p99 - overhead.direct.p99, 1)} ms for den langsomste af hundrede.
          </dd>
        </div>
        <div>
          <dt>Nye beskeder i sekundet</dt>
          <dd>
            <strong>{num(capacity.max_rps)}</strong> uden problemer i alle runder. Nogle runder klarede mere, men ikke
            hver gang, så det tæller ikke.
          </dd>
        </div>
        <div>
          <dt>Fejl, mens den primære AI var væk</dt>
          <dd>
            <strong>0</strong> af 1.637 beskeder i en mindre test med 8 kunder på én gang. En større test med 50 beskeder i
            sekundet er ikke færdig, fordi computeren havde for travlt med andre ting til at måle rigtigt.
          </dd>
        </div>
      </dl>
      <p>Vil du se mere, mens det kører, er der tre andre sider:</p>
      <ul className="links">
        <li><a href={`http://localhost:${ports.grafana}`}>Grafana</a> viser grafer over trafik, fejl, pris og ventetid.</li>
        <li><a href={`http://localhost:${ports.jaeger}`}>Jaeger</a> viser de enkelte trin for en besked. Vælg tjenesten "relay", og tryk Find Traces.</li>
        <li><a href={`http://localhost:${ports.relay}/admin/ui`}>Admin-siden</a> er til den, der passer relay. Nøglen i demoen er <code>local-dev-admin</code>.</li>
      </ul>
    </Chapter>
  );
}
