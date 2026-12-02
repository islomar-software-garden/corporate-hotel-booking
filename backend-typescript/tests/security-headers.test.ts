import { expect, test } from "vitest";

import { createApp } from "../src/app.ts";
import { HttpStatus } from "../src/http-status.ts";

function directives(csp: unknown): Record<string, string> {
  const parts = String(csp)
    .split(";")
    .map((part) => part.trim().split(/ (.*)/s));
  return Object.fromEntries(parts.map(([name, value]) => [name, value ?? ""]));
}

test.each(["/api/health", "/nope"])(
  "%s carries the Python backend's security headers",
  async (url) => {
    const app = await createApp();

    const { headers } = await app.inject(url);

    expect(directives(headers["content-security-policy"])).toEqual({
      "default-src": "'self'",
      "frame-ancestors": "'none'",
      "object-src": "'none'",
      "base-uri": "'self'",
      "form-action": "'self'",
    });
    expect(headers["strict-transport-security"]).toBe("max-age=31536000");
    expect(headers["x-content-type-options"]).toBe("nosniff");
    expect(headers["referrer-policy"]).toBe("strict-origin-when-cross-origin");
  },
);

test("no other helmet header is added: Python sends none", async () => {
  const app = await createApp();

  const { headers } = await app.inject("/api/health");

  expect(headers).not.toHaveProperty("cross-origin-opener-policy");
  expect(headers).not.toHaveProperty("x-frame-options");
});

test("an error answers 500 without its message, with the headers", async () => {
  const app = await createApp();
  app.get("/api/boom", async () => {
    throw new Error("secret detail");
  });

  const response = await app.inject("/api/boom");

  expect(response.statusCode).toBe(HttpStatus.INTERNAL_SERVER_ERROR);
  expect(response.json()).toEqual({ detail: "Internal Server Error" });
  expect(response.headers).toHaveProperty("content-security-policy");
});

test("a client error answers its standard phrase, not the message of the code that threw it", async () => {
  const app = await createApp();
  app.get("/api/conflict", async () => {
    throw Object.assign(new Error("secret detail"), { statusCode: HttpStatus.CONFLICT });
  });

  const response = await app.inject("/api/conflict");

  expect(response.statusCode).toBe(HttpStatus.CONFLICT);
  expect(response.json()).toEqual({ detail: "Conflict" });
});

test("a thrown error never answers with a success or redirect status", async () => {
  const app = await createApp();
  app.get("/api/odd", async () => {
    throw Object.assign(new Error("odd"), { statusCode: HttpStatus.FOUND });
  });

  const response = await app.inject("/api/odd");

  expect(response.statusCode).toBe(HttpStatus.INTERNAL_SERVER_ERROR);
  expect(response.json()).toEqual({ detail: "Internal Server Error" });
});
