// Open-model load: RATE new requests per second, no matter how slow the
// answers are. Every prompt is unique, so the cache never answers.
import http from "k6/http";
import { Trend } from "k6/metrics";

const BASE = __ENV.BASE, KEY = __ENV.KEY || "", RATE = Number(__ENV.RATE), DURATION = __ENV.DURATION;
const STREAM_SHARE = Number(__ENV.STREAM_SHARE || 0);
const RUN = __ENV.RUN || "run";

export const options = {
  discardResponseBodies: false,
  summaryTrendStats: ["p(50)", "p(95)", "p(99)", "max"],
  scenarios: {
    load: {
      executor: "constant-arrival-rate", rate: RATE, timeUnit: "1s", duration: DURATION,
      preAllocatedVUs: Math.ceil(RATE), maxVUs: RATE * 8, gracefulStop: "15s",
    },
  },
};

const req = new Trend("relay_req", true);     // total time
const ttfb = new Trend("relay_ttfb", true);   // time to first byte (streams: first token)

export default function () {
  const stream = Math.random() < STREAM_SHARE;
  const body = {
    model: __ENV.MODEL || "chat",
    messages: [
      { role: "system", content: "Du er en venlig assistent i en dansk kundeservice." },
      { role: "user", content: `Hej, kan I hjaelpe med min ordre? Reference ${RUN}-${__VU}-${__ITER}. ` +
                               "Pakken skulle vaere kommet i gaar, men den er ikke her endnu." },
    ],
  };
  if (stream) body.stream = true;
  const r = http.post(`${BASE}/v1/chat/completions`, JSON.stringify(body), {
    headers: { "content-type": "application/json", authorization: `Bearer ${KEY}` }, timeout: "30s",
  });
  let outcome = r.status === 200 ? "ok" : `http_${r.status}`;
  if (r.status === 200 && stream && !String(r.body).includes("[DONE]")) outcome = "stream_cut";
  const tags = { outcome, kind: stream ? "stream" : "json", provider: r.headers["X-Relay-Provider"] || "none",
                 attempts: r.headers["X-Relay-Attempts"] || "0" };
  req.add(r.timings.duration, tags);
  ttfb.add(r.timings.waiting, tags);
}
