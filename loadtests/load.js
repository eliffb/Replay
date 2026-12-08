// Creates runs through the API.
//
// MODE=closed (default): VUS users, each waits for its run to end before it
// starts the next one, until ITERATIONS runs were made. "N runs at once".
//
// MODE=open: RATE new runs per second for DURATION, whether or not the system
// keeps up. A slow system cannot slow the load down and so cannot hide its own
// slowness (coordinated omission).
//
// Run latency is not measured here: bench.py reads it from Postgres, so the
// polling interval does not blur it.
import { check, sleep } from "k6";
import http from "k6/http";

const API = __ENV.API || "http://api:8000";
const MODE = __ENV.MODE || "closed";
const ENDED = ["succeeded", "failed", "dead", "cancelled"];

const scenario =
  MODE === "open"
    ? {
        executor: "constant-arrival-rate",
        rate: Number(__ENV.RATE || 10),
        timeUnit: "1s",
        duration: __ENV.DURATION || "30s",
        preAllocatedVUs: 50,
        maxVUs: 500,
      }
    : {
        executor: "shared-iterations",
        vus: Number(__ENV.VUS || 10),
        iterations: Number(__ENV.ITERATIONS || 100),
        maxDuration: "15m",
      };

export const options = {
  scenarios: { load: scenario },
  summaryTrendStats: ["med", "p(95)", "p(99)", "max"],
};

const BODY = JSON.stringify({
  agent_def: { model: "bench" },
  input: { prompt: "benchmark" },
});

export default function () {
  const created = http.post(`${API}/runs`, BODY, {
    headers: { "Content-Type": "application/json" },
    tags: { name: "create" },
  });
  if (!check(created, { created: (r) => r.status === 201 })) return;
  if (MODE === "open") return;

  const url = `${API}/runs/${created.json("id")}`;
  for (;;) {
    sleep(0.25);
    const run = http.get(url, { tags: { name: "poll" } });
    if (run.status === 200 && ENDED.includes(run.json("status"))) return;
  }
}

export function handleSummary(data) {
  const value = (metric, key) => data.metrics[metric]?.values[key] ?? 0;
  const summary = {
    http_failed: value("http_req_failed", "rate"),
    http_p95_ms: value("http_req_duration", "p(95)"),
    dropped: value("dropped_iterations", "count"),
  };
  return { stdout: `SUMMARY ${JSON.stringify(summary)}\n` };
}
