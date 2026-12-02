import { Writable } from "node:stream";

import { InMemorySpanExporter, SimpleSpanProcessor } from "@opentelemetry/sdk-trace";
import { afterAll, beforeEach, expect, test, vi } from "vitest";

import { createApp } from "../src/app.ts";
import { loggerOptions } from "../src/logs.ts";
import { startTelemetry, telemetryFromEnv } from "../src/telemetry.ts";

const TRACE_ID = "0af7651916cd43dd8448eb211c80319c";
const exporter = new InMemorySpanExporter();
// The SDK registers itself globally, so this file starts it once.
const telemetry = startTelemetry({
  version: "abc123",
  spanProcessors: [new SimpleSpanProcessor({ exporter })],
});

beforeEach(() => exporter.reset());
afterAll(() => telemetry.shutdown());

/** The span ends and is exported just after the response: wait for the first one. */
async function finishedSpans() {
  await vi.waitFor(() => expect(exporter.getFinishedSpans()).not.toEqual([]));
  return exporter.getFinishedSpans();
}

async function tracedApp() {
  const lines: Record<string, unknown>[] = [];
  const stream = new Writable({
    write(chunk, _encoding, done) {
      lines.push(JSON.parse(String(chunk)));
      done();
    },
  });
  const app = await createApp({ telemetry, logger: { ...loggerOptions("my-project"), stream } });
  app.get("/api/things/:id", async (request) => {
    request.log.warn("looked up");
    return { ok: true };
  });
  return { app, lines };
}

test("a request gives one span with the route, the service and the version", async () => {
  const { app } = await tracedApp();

  await app.inject("/api/things/7");

  const spans = await finishedSpans();
  expect(spans).toHaveLength(1);
  expect(spans[0]?.attributes["http.route"]).toBe("/api/things/:id");
  expect(spans[0]?.resource.attributes).toMatchObject({
    "service.name": "chb-typescript",
    "service.version": "abc123",
  });
});

test("the caller's trace continues, even when the caller did not sample it", async () => {
  const { app } = await tracedApp();

  await app.inject({
    url: "/api/things/7",
    headers: { traceparent: `00-${TRACE_ID}-b7ad6b7169203331-00` },
  });

  expect((await finishedSpans()).map((span) => span.spanContext().traceId)).toEqual([TRACE_ID]);
});

test("health checks are neither traced nor logged", async () => {
  const { app, lines } = await tracedApp();

  await app.inject("/api/health");
  await app.inject("/api/health?probe=1");
  expect(lines).toEqual([]);

  // A later traced request shows that the health check's span is missing, not late.
  await app.inject("/api/things/7");
  const routes = (await finishedSpans()).map((span) => span.attributes["http.route"]);
  expect(routes).toEqual(["/api/things/:id"]);
});

test("a log line has the Cloud Logging shape and links to its trace", async () => {
  const { app, lines } = await tracedApp();

  await app.inject("/api/things/7");

  const span = (await finishedSpans())[0]?.spanContext();
  expect(lines.find((line) => line["message"] === "looked up")).toMatchObject({
    severity: "WARNING",
    time: expect.stringMatching(/^\d{4}-\d\d-\d\dT/),
    trace_id: span?.traceId,
    span_id: span?.spanId,
    "logging.googleapis.com/trace": `projects/my-project/traces/${span?.traceId}`,
    "logging.googleapis.com/spanId": span?.spanId,
    "logging.googleapis.com/trace_sampled": true,
  });
});

test("telemetry is off without an endpoint, or when the SDK is disabled", () => {
  expect(telemetryFromEnv({}, "dev")).toBeUndefined();
  expect(
    telemetryFromEnv(
      { OTEL_EXPORTER_OTLP_ENDPOINT: "http://lgtm:4318", OTEL_SDK_DISABLED: "true" },
      "dev",
    ),
  ).toBeUndefined();
});
