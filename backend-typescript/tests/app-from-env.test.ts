import { Writable } from "node:stream";

import { expect, test } from "vitest";

import { appFromEnv, portFromEnv } from "../src/app-from-env.ts";
import { HttpStatus } from "../src/http-status.ts";
import { telemetryFromEnv } from "../src/telemetry.ts";

function logSink() {
  const lines: Record<string, unknown>[] = [];
  const stream = new Writable({
    write(chunk, _encoding, done) {
      lines.push(JSON.parse(String(chunk)));
      done();
    },
  });
  return { lines, stream };
}

test("the version and the limits come from the environment", async () => {
  const app = await appFromEnv({ APP_VERSION: "abc123", MAX_REQUEST_BODY_BYTES: "10" }, logSink());

  expect((await app.inject("/api/health")).json()).toEqual({ status: "ok", version: "abc123" });
  expect(app.initialConfig.bodyLimit).toBe(10);
});

test("when telemetry setup fails, the app logs one warning and serves", async () => {
  const { lines, stream } = logSink();
  const startTelemetry = () => {
    throw new Error("no exporter");
  };

  const app = await appFromEnv({}, { stream, startTelemetry });

  expect((await app.inject("/api/health")).statusCode).toBe(HttpStatus.OK);
  expect(lines).toHaveLength(1);
  expect(lines[0]).toMatchObject({
    severity: "WARNING",
    message: "Telemetry is off: setup failed",
  });
});

test("telemetry is on when an endpoint is set", async () => {
  const telemetry = telemetryFromEnv({ OTEL_EXPORTER_OTLP_ENDPOINT: "http://127.0.0.1:9" }, "dev");

  expect(telemetry).toBeDefined();
  await telemetry?.shutdown();
});

test("the port is 8080 unless PORT says otherwise, and a bad PORT stops the start", () => {
  expect(portFromEnv({})).toBe(8080);
  expect(portFromEnv({ PORT: "9000" })).toBe(9000);
  expect(() => portFromEnv({ PORT: "http" })).toThrow("PORT");
  expect(() => portFromEnv({ PORT: "0" })).toThrow("PORT");
});
