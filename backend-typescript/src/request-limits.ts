/**
 * Request size limit and per-client rate limit, with the settings and answers of the Python
 * backend (`backend/src/chb/request_limits.py`).
 *
 * The counters live in this process: Cloud Run runs one instance (ADR-d5e6), so the count is exact.
 */
import rateLimit, { type RateLimitOptions } from "@fastify/rate-limit";
import type { FastifyInstance } from "fastify";

const WRITE_METHODS = new Set(["POST", "PUT", "PATCH", "DELETE"]);
const WINDOW_MILLISECONDS = 60_000;

export interface RequestLimits {
  maxBodyBytes: number;
  writesPerMinute: number;
  /** How many proxies in front of the app append to X-Forwarded-For. Cloud Run: 1. */
  trustedProxyHops: number;
  /** Upper bound on the rate limiter's table, so a flood from many IPs cannot grow it forever. */
  maxTrackedClients: number;
}

export const DEFAULT_LIMITS: Readonly<RequestLimits> = {
  maxBodyBytes: 65_536,
  writesPerMinute: 60,
  trustedProxyHops: 1,
  maxTrackedClients: 10_000,
};

export type Env = Readonly<Record<string, string | undefined>>;

export function intSetting(env: Env, name: string, fallback: number, minimum: number): number {
  const raw = env[name];
  if (raw === undefined || raw === "") return fallback;
  const value = /^[+-]?\d+$/.test(raw.trim()) ? Number(raw) : Number.NaN;
  if (!Number.isSafeInteger(value)) throw new Error(`${name} must be an integer, got '${raw}'`);
  if (value < minimum) throw new Error(`${name} must be at least ${minimum}, got ${value}`);
  return value;
}

export function limitsFromEnv(env: Env): RequestLimits {
  return {
    ...DEFAULT_LIMITS,
    maxBodyBytes: intSetting(env, "MAX_REQUEST_BODY_BYTES", DEFAULT_LIMITS.maxBodyBytes, 1),
    writesPerMinute: intSetting(
      env,
      "RATE_LIMIT_WRITES_PER_MINUTE",
      DEFAULT_LIMITS.writesPerMinute,
      1,
    ),
    trustedProxyHops: intSetting(env, "TRUSTED_PROXY_HOPS", DEFAULT_LIMITS.trustedProxyHops, 0),
  };
}

/**
 * The client IP, read from the right of X-Forwarded-For.
 *
 * Each trusted proxy appends the address it received the request from. The client writes the
 * entries to the left of those and can forge them, so they are never used. With zero hops, or
 * fewer entries than hops, the socket peer is used. Fastify's numeric `trustProxy` is not used:
 * with fewer entries than hops it trusts the leftmost entry.
 */
export function clientIp(
  forwardedFor: string | readonly string[] | undefined,
  peer: string | undefined,
  hops: number,
): string {
  if (hops > 0) {
    const entries = [forwardedFor ?? []]
      .flat()
      .flatMap((line) => line.split(","))
      .map((entry) => entry.trim())
      .filter((entry) => entry !== "");
    const client = entries.at(-hops);
    if (client !== undefined) return client;
  }
  return peer ?? "unknown";
}

/** One budget per client for every write, unknown paths included: a root hook, not a route option. */
export async function limitWrites(app: FastifyInstance, limits: RequestLimits): Promise<void> {
  await app.register(rateLimit, { global: false });
  // `cache` goes here, not in `register`: this limiter makes its own store from these options.
  const options: RateLimitOptions = {
    max: limits.writesPerMinute,
    timeWindow: WINDOW_MILLISECONDS,
    cache: limits.maxTrackedClients,
    keyGenerator: (request) =>
      clientIp(
        request.headers["x-forwarded-for"],
        request.socket.remoteAddress,
        limits.trustedProxyHops,
      ),
  };
  const count = app.createRateLimit(options);
  app.addHook("onRequest", async (request, reply) => {
    if (!WRITE_METHODS.has(request.method)) return;
    const result = await count(request);
    if (result.isAllowed || !result.isExceeded) return;
    return reply
      .code(429)
      .header("retry-after", String(Math.max(1, result.ttlInSeconds)))
      .send({ detail: "Too many requests. Try again later." });
  });
}
