/**
 * OpenTelemetry traces and metrics (ADR-c17d, ADR-8a8a), ported from `backend/src/chb/telemetry.py`.
 *
 * Environment variables choose where telemetry goes. The code is the same everywhere:
 * - No `OTEL_EXPORTER_OTLP_ENDPOINT` (tests, CI): no SDK, no hooks, nothing exported.
 * - `http://lgtm:4318` (`make dev`): OTLP/HTTP to the local Grafana.
 * - `https://telemetry.googleapis.com` (Cloud Run): OTLP/HTTP to Google's Telemetry API, with the
 *   runtime identity's token from the metadata server (`google-auth.ts`).
 *
 * Cloud Run throttles CPU once a response is sent, so a background export may never run.
 * `holdResponsesUntilFlushed` holds `res.end` until the request's spans are exported. Metrics
 * are flushed from the same place, at most once per interval, because Cloud Monitoring rejects
 * points written too often to one time series. There is no metric timer.
 *
 * Telemetry fails open: a slow or unreachable endpoint delays a response by at most
 * `flushTimeoutMs`, and after such a flush responses stop flushing for `breakerMs`. Spans then
 * wait in the batch queue (dropped past 2048). Only the span export decides the breaker.
 * Concurrent responses share the next pending flush, and flushes run one at a time.
 */
import { randomUUID } from "node:crypto";

import { FastifyOtelInstrumentation } from "@fastify/otel";
import { type Histogram, metrics } from "@opentelemetry/api";
import { type ExportResult, ExportResultCode } from "@opentelemetry/core";
import { OTLPMetricExporter } from "@opentelemetry/exporter-metrics-otlp-proto";
import { OTLPTraceExporter } from "@opentelemetry/exporter-trace-otlp-proto";
import { resourceFromAttributes } from "@opentelemetry/resources";
import { NodeSDK } from "@opentelemetry/sdk-node";
import { MetricReader, type PushMetricExporter } from "@opentelemetry/sdk-metrics";
import {
  AlwaysOnSampler,
  BatchSpanProcessor,
  type ReadableSpan,
  type SpanExporter,
} from "@opentelemetry/sdk-trace";
import type { FastifyInstance } from "fastify";

import { metadataTokenHeaders, usesGoogleAuth } from "./google-auth.ts";
import type { Env } from "./settings.ts";

export const HEALTH_PATH = "/api/health";
const SERVICE_NAME = "chb-typescript";
/** Upper bound on the latency a flush adds to one response. */
const FLUSH_TIMEOUT_MS = 2_000;
/** Per OTLP request. Below the flush timeout, so one export can finish. */
const EXPORT_TIMEOUT_MS = 1_000;
/** A healthy export takes milliseconds. A slower flush, or a failed one, opens the breaker. */
const SLOW_FLUSH_MS = 500;
const BREAKER_MS = 30_000;
const DEFAULT_METRIC_INTERVAL_MS = 60_000;
/**
 * Cloud Monitoring accepts one point per time series every 5 s and rejects the batch otherwise.
 * https://docs.cloud.google.com/monitoring/quotas
 */
const MIN_METRIC_SPACING_MS = 10_000;

interface Flushable {
  forceFlush(): Promise<void>;
}

/** Remembers failed exports: a batch processor's `forceFlush` resolves even when one failed. */
export class FailureTrackingSpanExporter implements SpanExporter {
  private failed = false;
  private readonly exporter: SpanExporter;

  constructor(exporter: SpanExporter) {
    this.exporter = exporter;
  }

  export(spans: ReadableSpan[], done: (result: ExportResult) => void): void {
    this.exporter.export(spans, (result) => {
      if (result.code !== ExportResultCode.SUCCESS) this.failed = true;
      done(result);
    });
  }

  takeFailure(): boolean {
    const failed = this.failed;
    this.failed = false;
    return failed;
  }

  shutdown(): Promise<void> {
    return this.exporter.shutdown();
  }

  forceFlush(): Promise<void> {
    return this.exporter.forceFlush?.() ?? Promise.resolve();
  }
}

/** Collects and exports only when flushed: Cloud Run gives a timer no CPU between requests. */
export class FlushedMetricReader extends MetricReader {
  private readonly exporter: PushMetricExporter;
  private readonly warn: (message: string) => void;

  constructor(exporter: PushMetricExporter, warn: (message: string) => void = () => {}) {
    super(
      exporter.selectAggregationTemporality
        ? { aggregationTemporalitySelector: (type) => exporter.selectAggregationTemporality!(type) }
        : {},
    );
    this.exporter = exporter;
    this.warn = warn;
  }

  protected async onForceFlush(): Promise<void> {
    const { resourceMetrics } = await this.collect();
    const result = await new Promise<ExportResult>((done) =>
      this.exporter.export(resourceMetrics, done),
    );
    // Retried at the next interval. Only spans decide the breaker.
    if (result.code !== ExportResultCode.SUCCESS)
      this.warn(`Metric export failed: ${String(result.error ?? "unknown error")}`);
  }

  protected onShutdown(): Promise<void> {
    return this.exporter.shutdown();
  }
}

export interface FlusherOptions {
  spans: Flushable;
  spanFailures: { takeFailure(): boolean };
  metrics?: Flushable | undefined;
  metricIntervalMs?: number;
  flushTimeoutMs?: number;
  slowFlushMs?: number;
  breakerMs?: number;
  clock?: () => number;
  warn?: (message: string) => void;
}

class ExportFailedError extends Error {}

export class TelemetryFlusher {
  private readonly options: Required<Omit<FlusherOptions, "metrics">> & { metrics?: Flushable };
  private lastMetricFlush = -Infinity;
  private skipUntil = -Infinity;
  /** The flush that callers join until it starts. */
  private next: Promise<number> | undefined;
  /** Flushes run one after another. */
  private queue: Promise<unknown> = Promise.resolve();

  constructor(options: FlusherOptions) {
    this.options = {
      spans: options.spans,
      spanFailures: options.spanFailures,
      ...(options.metrics ? { metrics: options.metrics } : {}),
      metricIntervalMs: options.metricIntervalMs ?? DEFAULT_METRIC_INTERVAL_MS,
      flushTimeoutMs: options.flushTimeoutMs ?? FLUSH_TIMEOUT_MS,
      slowFlushMs: options.slowFlushMs ?? SLOW_FLUSH_MS,
      breakerMs: options.breakerMs ?? BREAKER_MS,
      clock: options.clock ?? (() => performance.now()),
      warn: options.warn ?? (() => {}),
    };
  }

  set warn(warn: (message: string) => void) {
    this.options.warn = warn;
  }

  /** A flush that starts after this call. Joins the pending one if it has not started. */
  requestFlush(): Promise<number> {
    if (this.next !== undefined) return this.next;
    const flush: Promise<number> = this.queue.then(() => {
      if (this.next === flush) this.next = undefined;
      return this.flush();
    });
    this.next = flush;
    this.queue = flush.catch(() => {});
    return flush;
  }

  /** Exports spans, then metrics once per interval. Returns the ms the span export took. */
  private async flush(): Promise<number> {
    const { clock } = this.options;
    const started = clock();
    await this.options.spans.forceFlush();
    const spanMs = clock() - started;
    const failed = this.options.spanFailures.takeFailure();
    const now = clock();
    if (this.options.metrics && now - this.lastMetricFlush >= this.options.metricIntervalMs) {
      // Set before the export: a failing endpoint is retried once per interval, not more.
      this.lastMetricFlush = now;
      await this.options.metrics.forceFlush().catch(() => {});
    }
    if (failed) throw new ExportFailedError("span export failed");
    return spanMs;
  }

  /** Never rejects: telemetry must not fail a response. */
  async flushBeforeResponse(): Promise<void> {
    const { clock, flushTimeoutMs, slowFlushMs } = this.options;
    if (clock() < this.skipUntil) return;
    let timer: NodeJS.Timeout | undefined;
    try {
      const timeout = new Promise<never>((_, reject) => {
        timer = setTimeout(
          () => reject(new Error(`timed out after ${flushTimeoutMs} ms`)),
          flushTimeoutMs,
        );
      });
      const elapsed = await Promise.race([this.requestFlush(), timeout]);
      if (elapsed > slowFlushMs) this.openBreaker(`took ${(elapsed / 1000).toFixed(2)} s`);
    } catch (error) {
      // The flush may still run: it ends at the exporter's own timeout.
      this.openBreaker(`failed: ${error instanceof Error ? error.message : String(error)}`);
    } finally {
      clearTimeout(timer);
    }
  }

  private openBreaker(reason: string): void {
    const now = this.options.clock();
    if (now < this.skipUntil) return; // another response opened it: one warning is enough
    this.skipUntil = now + this.options.breakerMs;
    this.options.warn(
      `Telemetry flush ${reason}; responses skip flushing for ${this.options.breakerMs / 1000} s`,
    );
  }

  /** Exports what is left. Points from the last few seconds are dropped, not rejected. */
  async flushMetricsAtShutdown(): Promise<void> {
    if (
      this.options.metrics &&
      this.options.clock() - this.lastMetricFlush >= MIN_METRIC_SPACING_MS
    )
      await this.options.metrics.forceFlush().catch(() => {});
  }
}

/**
 * Holds the end of each response until telemetry is flushed. Cost: one export round trip.
 * The request span of a matched route has ended by then (@fastify/otel ends it in `onSend`).
 * A 404's span ends after the response and goes out with the next flush.
 * Before the flush, the request's duration is recorded, so its metric goes out with it.
 */
export function holdResponsesUntilFlushed(
  app: FastifyInstance,
  flusher: TelemetryFlusher,
  recordRequest: (request: RequestFacts) => void = () => {},
): void {
  app.addHook("onRequest", async (request, reply) => {
    const raw = reply.raw;
    const end = raw.end.bind(raw) as (...args: unknown[]) => unknown;
    raw.end = ((...args: unknown[]) => {
      recordRequest({
        method: request.method,
        route: request.routeOptions.url,
        status: raw.statusCode,
        seconds: reply.elapsedTime / 1000,
      });
      // The deferred end can throw (a destroyed socket): log it, never an unhandled rejection.
      void flusher
        .flushBeforeResponse()
        .then(() => end(...args))
        .catch((error: unknown) => request.log.error({ err: error }, "Ending the response failed"));
      return raw;
    }) as typeof raw.end;
  });
}

export interface RequestFacts {
  method: string;
  route: string | undefined;
  status: number;
  seconds: number;
}

/** `http.server.request.duration` with the stable HTTP semantic conventions, as Python records it. */
function requestRecorder(histogram: Histogram): (request: RequestFacts) => void {
  return ({ method, route, status, seconds }) =>
    histogram.record(seconds, {
      "http.request.method": method,
      "http.response.status_code": status,
      ...(route === undefined ? {} : { "http.route": route }),
    });
}

export interface Telemetry {
  /** Instruments the app: the request span, the duration metric and the flush. */
  register: (app: FastifyInstance) => Promise<void>;
  shutdown: () => Promise<void>;
  /** Set when the configuration cannot export metrics. The app logs it once at startup. */
  metricsOffReason?: string | undefined;
}

export interface TelemetryOptions {
  version: string;
  spanExporter: SpanExporter;
  /** Undefined: no metrics (see `metricsOffReason`). */
  metricExporter?: PushMetricExporter | undefined;
  metricsOffReason?: string | undefined;
  projectId?: string | undefined;
  platformAttributes?: Record<string, string>;
  metricIntervalMs?: number;
  flushTimeoutMs?: number;
  slowFlushMs?: number;
  breakerMs?: number;
}

export function startTelemetry({
  version,
  spanExporter,
  metricExporter,
  metricsOffReason,
  projectId,
  platformAttributes = {},
  ...flushOptions
}: TelemetryOptions): Telemetry {
  const instrumentation = new FastifyOtelInstrumentation({
    // `url` is the request's URL, query string included.
    ignorePaths: ({ url }) => url.split("?", 1)[0] === HEALTH_PATH,
    // One span per request, without a child span per hook and handler.
    instrumentHooks: false,
    instrumentHandler: false,
  });
  const spanExports = new FailureTrackingSpanExporter(spanExporter);
  const spanProcessor = new BatchSpanProcessor({ exporter: spanExports });
  let warn: (message: string) => void = () => {};
  const metricReader = metricExporter
    ? new FlushedMetricReader(metricExporter, (message) => warn(message))
    : undefined;
  const sdk = new NodeSDK({
    resource: resourceFromAttributes({
      ...platformAttributes,
      "service.name": SERVICE_NAME,
      "service.version": version,
      // Unique per process: two revisions running at once must not write the same series.
      "service.instance.id": randomUUID(),
      ...(projectId ? { "gcp.project_id": projectId } : {}),
    }),
    // The caller's sampled flag in `traceparent` does not decide. The trace ID is kept.
    sampler: new AlwaysOnSampler(),
    instrumentations: [instrumentation],
    spanProcessors: [spanProcessor],
    metricReaders: metricReader ? [metricReader] : [],
  });
  sdk.start();
  const flusher = new TelemetryFlusher({
    spans: spanProcessor,
    spanFailures: spanExports,
    metrics: metricReader,
    ...flushOptions,
  });
  const histogram = metrics
    .getMeter(SERVICE_NAME, version)
    .createHistogram("http.server.request.duration", {
      unit: "s",
      description: "Duration of HTTP server requests.",
    });
  return {
    metricsOffReason,
    register: async (app) => {
      await app.register(instrumentation.plugin());
      warn = (message) => app.log.warn(message);
      flusher.warn = warn;
      holdResponsesUntilFlushed(app, flusher, requestRecorder(histogram));
      if (metricsOffReason) app.log.warn(metricsOffReason);
    },
    shutdown: async () => {
      await flusher.flushMetricsAtShutdown();
      await sdk.shutdown();
    },
  };
}

/**
 * Resource attributes for Cloud Run. Empty elsewhere.
 *
 * telemetry.googleapis.com writes metrics to the `prometheus_target` monitored resource. Its
 * required `location` label comes from `cloud.region`: without it every point is rejected with
 * 400 "Unrecognized region or location". `cloud.platform` sets the `cluster` label to `__run__`.
 * Cloud Run sets `K_SERVICE` and `K_REVISION` but no region variable, so Terraform sets
 * `GOOGLE_CLOUD_REGION`. https://docs.cloud.google.com/stackdriver/docs/reference/telemetry/v1.metrics
 */
export function cloudRunAttributes(env: Env): Record<string, string> {
  const attributes: Record<string, string> = {};
  const region = env["GOOGLE_CLOUD_REGION"];
  if (region) {
    attributes["cloud.provider"] = "gcp";
    attributes["cloud.region"] = region;
  }
  const service = env["K_SERVICE"];
  if (service) {
    attributes["cloud.provider"] = "gcp";
    attributes["cloud.platform"] = "gcp_cloud_run";
    attributes["faas.name"] = service;
    const revision = env["K_REVISION"];
    if (revision) attributes["faas.version"] = revision;
  }
  return attributes;
}

export function telemetryFromEnv(env: Env, version: string): Telemetry | undefined {
  const options = telemetryOptionsFromEnv(env, version);
  return options === undefined ? undefined : startTelemetry(options);
}

/** The settings `telemetryFromEnv` starts with. Undefined: telemetry is off. */
export function telemetryOptionsFromEnv(env: Env, version: string): TelemetryOptions | undefined {
  const endpoint = (env["OTEL_EXPORTER_OTLP_ENDPOINT"] ?? "").replace(/\/+$/, "");
  if (!endpoint || env["OTEL_SDK_DISABLED"]?.toLowerCase() === "true") return undefined;

  const google = usesGoogleAuth(endpoint);
  const headers = google ? { headers: metadataTokenHeaders() } : {};
  const exporterOptions = { timeoutMillis: EXPORT_TIMEOUT_MS, ...headers };
  const platformAttributes = cloudRunAttributes(env);
  const metricsOffReason =
    google && !("cloud.region" in platformAttributes)
      ? "Metrics are off: GOOGLE_CLOUD_REGION is not set, and telemetry.googleapis.com rejects metrics without a location"
      : undefined;
  const interval = Number(env["OTEL_METRIC_EXPORT_INTERVAL"] ?? DEFAULT_METRIC_INTERVAL_MS);
  return {
    version,
    spanExporter: new OTLPTraceExporter({ url: `${endpoint}/v1/traces`, ...exporterOptions }),
    metricExporter: metricsOffReason
      ? undefined
      : new OTLPMetricExporter({ url: `${endpoint}/v1/metrics`, ...exporterOptions }),
    metricsOffReason,
    projectId: env["GOOGLE_CLOUD_PROJECT"],
    platformAttributes,
    metricIntervalMs:
      Number.isFinite(interval) && interval > 0 ? interval : DEFAULT_METRIC_INTERVAL_MS,
  };
}
