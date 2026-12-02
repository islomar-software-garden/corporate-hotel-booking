/** The production entry point. Telemetry fails open: without it the app still starts and serves. */
import { createApp } from "./app.ts";
import { loggerOptions } from "./logs.ts";
import { limitsFromEnv } from "./request-limits.ts";
import { type Telemetry, telemetryFromEnv } from "./telemetry.ts";

const env = process.env;
const version = env["APP_VERSION"] ?? "dev";

let telemetry: Telemetry | undefined;
let telemetryError: unknown;
try {
  telemetry = telemetryFromEnv(env, version);
} catch (error) {
  telemetryError = error;
}

const app = await createApp({
  version,
  limits: limitsFromEnv(env),
  telemetry,
  logger: loggerOptions(env["GOOGLE_CLOUD_PROJECT"]),
});
if (telemetryError !== undefined)
  app.log.warn({ err: telemetryError }, "Telemetry is off: setup failed");

for (const signal of ["SIGINT", "SIGTERM"] as const) {
  process.once(signal, () => void app.close());
}

await app.listen({ host: "0.0.0.0", port: Number(env["PORT"] ?? 8080) });
