import { Readable } from "node:stream";

import { afterEach, beforeEach, describe, expect, test, vi } from "vitest";

import { createApp } from "../src/app.ts";
import { HttpStatus } from "../src/http-status.ts";
import {
  clientIp,
  DEFAULT_LIMITS,
  limitsFromEnv,
  type RequestLimits,
} from "../src/request-limits.ts";

const SMALL: RequestLimits = { ...DEFAULT_LIMITS, maxBodyBytes: 100, writesPerMinute: 3 };

// The app has no write route yet: the tests add one that reads the body.
async function appWithEcho(limits: RequestLimits) {
  const app = await createApp({ limits });
  app.route({
    method: ["POST", "PUT"],
    url: "/api/echo",
    handler: async (request) => ({ size: String(request.body).length }),
  });
  const write = (
    size: number,
    headers: Record<string, string> = {},
    method: "POST" | "PUT" = "POST",
  ) =>
    app.inject({
      method,
      url: "/api/echo",
      headers: { "content-type": "text/plain", ...headers },
      payload: "x".repeat(size),
    });
  return { app, write };
}

describe("body size", () => {
  test("a body over the limit gets 413 with the security headers", async () => {
    const { write } = await appWithEcho(SMALL);

    const response = await write(101);

    expect(response.statusCode).toBe(HttpStatus.PAYLOAD_TOO_LARGE);
    expect(response.json()).toEqual({ detail: "Request body is larger than 100 bytes." });
    expect(response.headers).toHaveProperty("content-security-policy");
  });

  test("a body of exactly the limit passes", async () => {
    const { write } = await appWithEcho(SMALL);

    const response = await write(100);

    expect(response.statusCode).toBe(HttpStatus.OK);
    expect(response.json()).toEqual({ size: 100 });
  });

  test("a body without a declared length is counted as it arrives", async () => {
    const { app } = await appWithEcho(SMALL);

    const response = await app.inject({
      method: "POST",
      url: "/api/echo",
      headers: { "content-type": "text/plain" },
      payload: Readable.from([Buffer.alloc(60, "x"), Buffer.alloc(60, "x")]),
    });

    expect(response.statusCode).toBe(HttpStatus.PAYLOAD_TOO_LARGE);
  });
});

describe("rate of writes", () => {
  beforeEach(() => {
    vi.useFakeTimers({ toFake: ["Date"], now: 1_000_000 });
  });
  afterEach(() => {
    vi.useRealTimers();
  });

  test("requests over the rate get 429 with Retry-After and the security headers", async () => {
    const { write } = await appWithEcho(SMALL);
    for (let i = 0; i < 3; i++) expect((await write(1)).statusCode).toBe(HttpStatus.OK);

    const blocked = await write(1);

    expect(blocked.statusCode).toBe(HttpStatus.TOO_MANY_REQUESTS);
    expect(blocked.headers["retry-after"]).toBe("60");
    expect(blocked.json()).toEqual({ detail: "Too many requests. Try again later." });
    expect(blocked.headers).toHaveProperty("content-security-policy");
  });

  test("the window resets after a minute and Retry-After counts down", async () => {
    const { write } = await appWithEcho(SMALL);
    for (let i = 0; i < 3; i++) await write(1);

    vi.setSystemTime(1_030_000);
    expect((await write(1)).headers["retry-after"]).toBe("30");

    vi.setSystemTime(1_060_001);
    expect((await write(1)).statusCode).toBe(HttpStatus.OK);
  });

  test("reads are not limited", async () => {
    const { app } = await appWithEcho(SMALL);

    for (let i = 0; i < 20; i++) {
      expect((await app.inject("/api/health")).statusCode).toBe(HttpStatus.OK);
    }
  });

  test("all write methods and unknown paths share one budget", async () => {
    const { app, write } = await appWithEcho(SMALL);
    await write(1);
    await write(1, {}, "PUT");
    expect((await app.inject({ method: "DELETE", url: "/api/nope" })).statusCode).toBe(
      HttpStatus.NOT_FOUND,
    );

    expect((await write(1)).statusCode).toBe(HttpStatus.TOO_MANY_REQUESTS);
    expect((await app.inject({ method: "DELETE", url: "/api/nope" })).statusCode).toBe(
      HttpStatus.TOO_MANY_REQUESTS,
    );
  });

  test("each client has its own budget, and a forged left entry does not change the client", async () => {
    const { write } = await appWithEcho(SMALL);
    for (let i = 0; i < 3; i++) await write(1, { "x-forwarded-for": `10.0.0.${i}, 198.51.100.1` });

    expect((await write(1, { "x-forwarded-for": "10.9.9.9, 198.51.100.1" })).statusCode).toBe(
      HttpStatus.TOO_MANY_REQUESTS,
    );
    expect((await write(1, { "x-forwarded-for": "198.51.100.2" })).statusCode).toBe(HttpStatus.OK);
  });

  test("the table of clients stays bounded: the oldest client is forgotten", async () => {
    const { write } = await appWithEcho({ ...SMALL, writesPerMinute: 1, maxTrackedClients: 2 });
    const from = (ip: string) => write(1, { "x-forwarded-for": ip });
    await from("198.51.100.1");
    expect((await from("198.51.100.1")).statusCode).toBe(HttpStatus.TOO_MANY_REQUESTS);

    await from("198.51.100.2");
    await from("198.51.100.3");

    expect((await from("198.51.100.1")).statusCode).toBe(HttpStatus.OK);
  });
});

describe("client IP", () => {
  test("takes the entry the trusted proxy appended", () => {
    expect(clientIp("1.1.1.1, 2.2.2.2", "10.1.1.1", 1)).toBe("2.2.2.2");
    expect(clientIp("1.1.1.1, 2.2.2.2", "10.1.1.1", 2)).toBe("1.1.1.1");
  });

  test("reads repeated header lines as one list", () => {
    expect(clientIp(["6.6.6.6", "1.1.1.1, 2.2.2.2"], "10.1.1.1", 1)).toBe("2.2.2.2");
    expect(clientIp(["6.6.6.6", "1.1.1.1, 2.2.2.2"], "10.1.1.1", 3)).toBe("6.6.6.6");
  });

  test("falls back to the socket peer", () => {
    expect(clientIp(undefined, "10.1.1.1", 1)).toBe("10.1.1.1");
    expect(clientIp("2.2.2.2", "10.1.1.1", 2)).toBe("10.1.1.1");
    expect(clientIp(undefined, undefined, 1)).toBe("unknown");
  });

  test("ignores the header with zero hops", () => {
    expect(clientIp("2.2.2.2", "10.1.1.1", 0)).toBe("10.1.1.1");
  });
});

describe("settings", () => {
  test("the defaults are the Python backend's", () => {
    expect(limitsFromEnv({})).toEqual({
      maxBodyBytes: 65_536,
      writesPerMinute: 60,
      trustedProxyHops: 1,
      maxTrackedClients: 10_000,
    });
  });

  test("they come from the same environment variables", () => {
    const env = {
      MAX_REQUEST_BODY_BYTES: "1024",
      RATE_LIMIT_WRITES_PER_MINUTE: "5",
      TRUSTED_PROXY_HOPS: "0",
    };

    expect(limitsFromEnv(env)).toMatchObject({
      maxBodyBytes: 1024,
      writesPerMinute: 5,
      trustedProxyHops: 0,
    });
  });

  test.each([
    ["MAX_REQUEST_BODY_BYTES", "0"],
    ["MAX_REQUEST_BODY_BYTES", "lots"],
    ["RATE_LIMIT_WRITES_PER_MINUTE", "-1"],
    ["TRUSTED_PROXY_HOPS", "-1"],
  ])("an invalid %s=%s stops the start", (name, value) => {
    expect(() => limitsFromEnv({ [name]: value })).toThrow(name);
  });
});
