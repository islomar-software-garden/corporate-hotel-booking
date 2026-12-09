import { ExportResultCode } from "@opentelemetry/core";
import { MeterProvider, type PushMetricExporter } from "@opentelemetry/sdk-metrics";
import Fastify from "fastify";
import { expect, test, vi } from "vitest";

import {
  FlushedMetricReader,
  holdResponsesUntilFlushed,
  TelemetryFlusher,
} from "../src/telemetry.ts";

/** Fakes for the span processor, its failure record and the metric reader, on a fake clock. */
function fakes({ spanFlushMs = 0 } = {}) {
  const state = {
    now: 0,
    spanFlushes: 0,
    metricFlushes: 0,
    failNext: false,
    hang: false,
    warnings: [] as string[],
  };
  const flusher = new TelemetryFlusher({
    spans: {
      forceFlush: async () => {
        state.spanFlushes += 1;
        state.now += spanFlushMs;
        if (state.hang) await new Promise(() => {});
      },
    },
    spanFailures: {
      takeFailure: () => {
        const failed = state.failNext;
        state.failNext = false;
        return failed;
      },
    },
    metrics: {
      forceFlush: async () => {
        state.metricFlushes += 1;
      },
    },
    metricIntervalMs: 60_000,
    flushTimeoutMs: 50,
    slowFlushMs: 500,
    breakerMs: 30_000,
    clock: () => state.now,
    warn: (message) => state.warnings.push(message),
  });
  return { flusher, state };
}

async function appWith(flusher: TelemetryFlusher) {
  const app = Fastify();
  holdResponsesUntilFlushed(app, flusher);
  app.get("/api/things", async () => ({ ok: true }));
  await app.ready();
  return app;
}

test("the response ends only after the spans are flushed", async () => {
  const { flusher, state } = fakes();
  const app = await appWith(flusher);

  const response = await app.inject("/api/things");

  expect(response.statusCode).toBe(200);
  expect(response.json()).toEqual({ ok: true });
  expect(state.spanFlushes).toBe(1);
});

test("metrics are flushed at most once per interval", async () => {
  const { flusher, state } = fakes();
  const app = await appWith(flusher);

  await app.inject("/api/things");
  state.now += 10_000;
  await app.inject("/api/things");
  expect(state.metricFlushes).toBe(1);

  state.now += 60_000;
  await app.inject("/api/things");
  expect(state.metricFlushes).toBe(2);
});

test("a failed span export answers anyway and stops flushing for the breaker period", async () => {
  const { flusher, state } = fakes();
  const app = await appWith(flusher);
  state.failNext = true;

  expect((await app.inject("/api/things")).statusCode).toBe(200);
  expect((await app.inject("/api/things")).statusCode).toBe(200);
  expect(state.spanFlushes).toBe(1);
  expect(state.warnings).toEqual([expect.stringContaining("Telemetry flush failed")]);

  state.now += 30_000;
  await app.inject("/api/things");
  expect(state.spanFlushes).toBe(2);
});

test("a slow flush opens the breaker", async () => {
  const { flusher, state } = fakes({ spanFlushMs: 800 });
  const app = await appWith(flusher);

  await app.inject("/api/things");
  await app.inject("/api/things");

  expect(state.spanFlushes).toBe(1);
  expect(state.warnings).toEqual([expect.stringContaining("took 0.80 s")]);
});

test("a hanging endpoint delays a response by at most the flush timeout", async () => {
  const { flusher, state } = fakes();
  const app = await appWith(flusher);
  state.hang = true;

  const started = performance.now();
  const response = await app.inject("/api/things");

  expect(response.statusCode).toBe(200);
  expect(performance.now() - started).toBeLessThan(1_000);
  expect(state.warnings).toEqual([expect.stringContaining("Telemetry flush failed")]);
});

test("concurrent responses share the next flush", async () => {
  const { flusher, state } = fakes();

  await Promise.all([flusher.requestFlush(), flusher.requestFlush(), flusher.requestFlush()]);

  expect(state.spanFlushes).toBe(1);
});

test("an end that throws after the flush is logged, and the server keeps running", async () => {
  const { flusher } = fakes();
  const errors: unknown[] = [];
  const app = Fastify({
    logger: { level: "error", stream: { write: (line: string) => errors.push(JSON.parse(line)) } },
  });
  // Registered first, so the flush hook defers this end: it ends the response, then throws.
  app.addHook("onRequest", async (_request, reply) => {
    const end = reply.raw.end.bind(reply.raw) as (...args: unknown[]) => unknown;
    reply.raw.end = ((...args: unknown[]) => {
      end(...args);
      throw new Error("socket gone");
    }) as typeof reply.raw.end;
  });
  holdResponsesUntilFlushed(app, flusher);
  app.get("/api/things", async () => ({ ok: true }));

  expect((await app.inject("/api/things")).statusCode).toBe(200);
  await vi.waitFor(() =>
    expect(errors).toContainEqual(expect.objectContaining({ msg: "Ending the response failed" })),
  );
});

test("a failed metric export warns and does not throw", async () => {
  const warnings: string[] = [];
  const failing: PushMetricExporter = {
    export: (_metrics, done) => done({ code: ExportResultCode.FAILED, error: new Error("403") }),
    forceFlush: async () => {},
    shutdown: async () => {},
  };
  const reader = new FlushedMetricReader(failing, (message) => warnings.push(message));
  const provider = new MeterProvider({ readers: [reader] });
  provider.getMeter("test").createCounter("requests").add(1);

  await reader.forceFlush();

  expect(warnings).toEqual(["Metric export failed: Error: 403"]);
  await provider.shutdown();
});
