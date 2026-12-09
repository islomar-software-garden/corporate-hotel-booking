import { Writable } from "node:stream";

import {
  AggregationTemporality,
  DataPointType,
  InMemoryMetricExporter,
} from "@opentelemetry/sdk-metrics";
import { InMemorySpanExporter } from "@opentelemetry/sdk-trace";
import { afterAll, beforeEach, expect, test, vi } from "vitest";

import { createApp } from "../src/app.ts";
import { loggerOptions } from "../src/logs.ts";
import { startTelemetry, telemetryFromEnv, telemetryOptionsFromEnv } from "../src/telemetry.ts";

const TRACE_ID = "0af7651916cd43dd8448eb211c80319c";
const exporter = new InMemorySpanExporter();
const metricExporter = new InMemoryMetricExporter(AggregationTemporality.CUMULATIVE);
// The SDK registers itself globally, so this file starts it once.
// Metrics go out with every flush here: an interval of 0.
const telemetry = startTelemetry({
  version: "abc123",
  spanExporter: exporter,
  metricExporter,
  metricIntervalMs: 0,
});

beforeEach(() => {
  exporter.reset();
  metricExporter.reset();
});

/** The `http.server.request.duration` points of the last metric export, by route. */
function durationPoints() {
  const last = metricExporter.getMetrics().at(-1);
  const metric = last?.scopeMetrics
    .flatMap((scope) => scope.metrics)
    .find((candidate) => candidate.descriptor.name === "http.server.request.duration");
  if (metric?.dataPointType !== DataPointType.HISTOGRAM) return [];
  return metric.dataPoints.map((point) => ({
    attributes: point.attributes,
    count: point.value.count,
  }));
}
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

test("the response ends after its span and its duration metric are exported", async () => {
  const { app } = await tracedApp();

  await app.inject("/api/things/7");

  // No waiting: the flush ran before the response ended.
  expect(exporter.getFinishedSpans()).toHaveLength(1);
  expect(durationPoints()).toContainEqual({
    attributes: {
      "http.request.method": "GET",
      "http.route": "/api/things/:id",
      "http.response.status_code": 200,
    },
    count: expect.any(Number),
  });
});

test("health checks still record their request metric", async () => {
  const { app } = await tracedApp();

  await app.inject("/api/health");
  await app.inject("/api/health");

  expect(exporter.getFinishedSpans()).toEqual([]);
  expect(durationPoints()).toContainEqual(
    expect.objectContaining({
      attributes: expect.objectContaining({ "http.route": "/api/health" }),
    }),
  );
});

test("Cloud Run settings: Google's endpoint, the region and the service name", () => {
  const options = telemetryOptionsFromEnv(
    {
      OTEL_EXPORTER_OTLP_ENDPOINT: "https://telemetry.googleapis.com/",
      GOOGLE_CLOUD_PROJECT: "my-project",
      GOOGLE_CLOUD_REGION: "europe-west1",
      K_SERVICE: "chb-typescript",
      K_REVISION: "chb-typescript-00007-abc",
    },
    "abc123",
  );

  expect(options?.metricExporter).toBeDefined();
  expect(options?.metricsOffReason).toBeUndefined();
  expect(options?.projectId).toBe("my-project");
  expect(options?.platformAttributes).toEqual({
    "cloud.provider": "gcp",
    "cloud.region": "europe-west1",
    "cloud.platform": "gcp_cloud_run",
    "faas.name": "chb-typescript",
    "faas.version": "chb-typescript-00007-abc",
  });
});

test("metrics are off on Google's endpoint without a region, and the reason is given", () => {
  const options = telemetryOptionsFromEnv(
    { OTEL_EXPORTER_OTLP_ENDPOINT: "https://telemetry.googleapis.com" },
    "abc123",
  );

  expect(options?.metricExporter).toBeUndefined();
  expect(options?.metricsOffReason).toMatch(/GOOGLE_CLOUD_REGION/);
});

test("a local endpoint exports metrics without a region", () => {
  expect(
    telemetryOptionsFromEnv({ OTEL_EXPORTER_OTLP_ENDPOINT: "http://lgtm:4318" }, "dev")
      ?.metricExporter,
  ).toBeDefined();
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
