/** The production app, built from environment variables. Telemetry fails open: without it the app still serves. */
import { createApp } from "./app.ts";
import { loggerOptions } from "./logs.ts";
import { limitsFromEnv } from "./request-limits.ts";
import { type Env, intSetting } from "./settings.ts";
import { type Telemetry, telemetryFromEnv } from "./telemetry.ts";

export interface StartOptions {
  /** Where log lines go. Default: stdout. */
  stream?: NodeJS.WritableStream;
  startTelemetry?: typeof telemetryFromEnv;
}

export function portFromEnv(env: Env): number {
  return intSetting(env, "PORT", 8080, 1);
}

export async function appFromEnv(
  env: Env,
  { stream, startTelemetry = telemetryFromEnv }: StartOptions = {},
) {
  const version = env["APP_VERSION"] ?? "dev";
  const limits = limitsFromEnv(env);
  let telemetry: Telemetry | undefined;
  let failure: unknown;
  try {
    telemetry = startTelemetry(env, version);
  } catch (error) {
    failure = error;
  }
  const logger = { ...loggerOptions(env["GOOGLE_CLOUD_PROJECT"]), ...(stream ? { stream } : {}) };
  const staticDir = env["STATIC_DIR"] || undefined;
  const app = await createApp({ version, limits, telemetry, logger, staticDir });
  if (failure !== undefined) app.log.warn({ err: failure }, "Telemetry is off: setup failed");
  return app;
}
