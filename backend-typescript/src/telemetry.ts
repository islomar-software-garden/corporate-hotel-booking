/**
 * OpenTelemetry traces (ADR-c17d, ADR-8a8a). Off without `OTEL_EXPORTER_OTLP_ENDPOINT`.
 *
 * Not here yet, and needed before the first deploy to Cloud Run: Google authentication for
 * telemetry.googleapis.com, metrics, and the flush before the response ends
 * (`FlushTelemetry` in `backend/src/chb/telemetry.py`).
 */
import { FastifyOtelInstrumentation } from "@fastify/otel";
import { resourceFromAttributes } from "@opentelemetry/resources";
import { NodeSDK } from "@opentelemetry/sdk-node";
import { AlwaysOnSampler, type SpanProcessor } from "@opentelemetry/sdk-trace";
import type { FastifyPluginCallback } from "fastify";

import type { Env } from "./settings.ts";

export const HEALTH_PATH = "/api/health";
const SERVICE_NAME = "chb-typescript";

export interface Telemetry {
  plugin: FastifyPluginCallback;
  shutdown: () => Promise<void>;
}

export interface TelemetryOptions {
  version: string;
  /** Default: the OTLP exporter that the `OTEL_*` environment variables describe. */
  spanProcessors?: SpanProcessor[];
}

export function startTelemetry({ version, spanProcessors }: TelemetryOptions): Telemetry {
  const instrumentation = new FastifyOtelInstrumentation({
    // `url` is the request's URL, query string included.
    ignorePaths: ({ url }) => url.split("?", 1)[0] === HEALTH_PATH,
    // One span per request, without a child span per hook and handler.
    instrumentHooks: false,
    instrumentHandler: false,
  });
  const sdk = new NodeSDK({
    resource: resourceFromAttributes({ "service.name": SERVICE_NAME, "service.version": version }),
    // The caller's sampled flag in `traceparent` does not decide. The trace ID is kept.
    sampler: new AlwaysOnSampler(),
    instrumentations: [instrumentation],
    ...(spanProcessors ? { spanProcessors } : {}),
  });
  sdk.start();
  return { plugin: instrumentation.plugin(), shutdown: () => sdk.shutdown() };
}

export function telemetryFromEnv(env: Env, version: string): Telemetry | undefined {
  if (!env["OTEL_EXPORTER_OTLP_ENDPOINT"] || env["OTEL_SDK_DISABLED"]?.toLowerCase() === "true")
    return undefined;
  return startTelemetry({ version });
}
