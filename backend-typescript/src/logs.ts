/**
 * JSON log lines on stdout, in the shape Cloud Logging reads.
 * See https://cloud.google.com/logging/docs/structured-logging.
 */
import { isSpanContextValid, trace, TraceFlags } from "@opentelemetry/api";
import type { FastifyLoggerOptions } from "fastify";
import type { LoggerOptions } from "pino";

const SEVERITIES: Readonly<Record<string, string>> = {
  trace: "DEBUG",
  debug: "DEBUG",
  info: "INFO",
  warn: "WARNING",
  error: "ERROR",
  fatal: "CRITICAL",
};

function traceFields(projectId: string | undefined): Record<string, unknown> {
  const context = trace.getActiveSpan()?.spanContext();
  if (context === undefined || !isSpanContextValid(context)) return {};
  return {
    // Plain IDs: the local Grafana links logs to traces with these.
    trace_id: context.traceId,
    span_id: context.spanId,
    ...(projectId
      ? { "logging.googleapis.com/trace": `projects/${projectId}/traces/${context.traceId}` }
      : {}),
    "logging.googleapis.com/spanId": context.spanId,
    "logging.googleapis.com/trace_sampled": (context.traceFlags & TraceFlags.SAMPLED) !== 0,
  };
}

export function loggerOptions(projectId?: string): FastifyLoggerOptions & LoggerOptions {
  return {
    level: "info",
    base: null,
    messageKey: "message",
    timestamp: () => `,"time":"${new Date().toISOString()}"`,
    formatters: { level: (label) => ({ severity: SEVERITIES[label] ?? "DEFAULT" }) },
    mixin: () => traceFields(projectId),
  };
}
