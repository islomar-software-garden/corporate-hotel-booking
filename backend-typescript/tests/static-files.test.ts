import { mkdirSync, mkdtempSync, rmSync, symlinkSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";

import { afterAll, beforeAll, expect, test } from "vitest";

import { createApp } from "../src/app.ts";
import { appFromEnv } from "../src/app-from-env.ts";
import { HttpStatus } from "../src/http-status.ts";

// A frontend build like `frontend/dist`: index.html at the root, hashed files in assets/ (CHB-229).
let root: string;
let outside: string;

beforeAll(() => {
  root = mkdtempSync(join(tmpdir(), "chb-static-"));
  outside = mkdtempSync(join(tmpdir(), "chb-outside-"));
  mkdirSync(join(root, "assets"));
  writeFileSync(join(root, "index.html"), "<!doctype html><title>CHB</title>");
  writeFileSync(join(root, "assets", "app-1a2b.js"), "console.log('chb');");
  writeFileSync(join(root, "assets", "app-1a2b.css"), "body{}");
  writeFileSync(join(root, "favicon.svg"), "<svg/>");
  writeFileSync(join(outside, "secret.txt"), "secret");
  symlinkSync(join(outside, "secret.txt"), join(root, "link.txt"));
});

afterAll(() => {
  rmSync(root, { recursive: true, force: true });
  rmSync(outside, { recursive: true, force: true });
});

test("the root serves index.html, like the Python backend", async () => {
  const app = await createApp({ staticDir: root });

  const response = await app.inject({ method: "GET", url: "/" });

  expect(response.statusCode).toBe(HttpStatus.OK);
  expect(response.headers["content-type"]).toBe("text/html; charset=utf-8");
  expect(response.body).toBe("<!doctype html><title>CHB</title>");
});

test("a file of the build is served with its content type", async () => {
  const app = await createApp({ staticDir: root });

  const js = await app.inject({ method: "GET", url: "/assets/app-1a2b.js" });
  const css = await app.inject({ method: "GET", url: "/assets/app-1a2b.css" });
  const svg = await app.inject({ method: "GET", url: "/favicon.svg" });

  expect(js.statusCode).toBe(HttpStatus.OK);
  expect(js.headers["content-type"]).toBe("text/javascript; charset=utf-8");
  expect(js.body).toBe("console.log('chb');");
  expect(css.headers["content-type"]).toBe("text/css; charset=utf-8");
  expect(svg.headers["content-type"]).toBe("image/svg+xml");
});

test("hashed assets are cached for a year, index.html is revalidated", async () => {
  const app = await createApp({ staticDir: root });

  const asset = await app.inject({ method: "GET", url: "/assets/app-1a2b.js" });
  const index = await app.inject({ method: "GET", url: "/" });

  expect(asset.headers["cache-control"]).toBe("public, max-age=31536000, immutable");
  expect(index.headers["cache-control"]).toBe("no-cache");
  expect(index.headers["last-modified"]).toMatch(/GMT$/);
});

test("an unchanged file answers 304 to If-Modified-Since", async () => {
  const app = await createApp({ staticDir: root });
  const first = await app.inject({ method: "GET", url: "/" });

  const again = await app.inject({
    method: "GET",
    url: "/",
    headers: { "if-modified-since": String(first.headers["last-modified"]) },
  });
  const older = await app.inject({
    method: "GET",
    url: "/",
    headers: { "if-modified-since": "Thu, 01 Jan 1970 00:00:00 GMT" },
  });

  expect(again.statusCode).toBe(HttpStatus.NOT_MODIFIED);
  expect(again.body).toBe("");
  expect(older.statusCode).toBe(HttpStatus.OK);
});

test("common build outputs get their content type, not octet-stream", async () => {
  // Its own folder: the shared fixture stays as the other tests expect it.
  const folder = mkdtempSync(join(tmpdir(), "chb-types-"));
  const app = await createApp({ staticDir: folder });
  try {
    for (const [name, type] of [
      ["font.woff", "font/woff"],
      ["photo.jpg", "image/jpeg"],
      ["site.webmanifest", "application/manifest+json"],
      ["module.wasm", "application/wasm"],
    ] as const) {
      writeFileSync(join(folder, name), "x");

      const response = await app.inject({ method: "GET", url: `/${name}` });

      expect(response.headers["content-type"]).toBe(type);
    }
  } finally {
    rmSync(folder, { recursive: true, force: true });
  }
});

test("a static file carries the security headers", async () => {
  const app = await createApp({ staticDir: root });

  const response = await app.inject({ method: "GET", url: "/" });

  expect(response.headers["content-security-policy"]).toContain("default-src 'self'");
  expect(response.headers["x-content-type-options"]).toBe("nosniff");
});

test("HEAD answers like GET without a body", async () => {
  const app = await createApp({ staticDir: root });

  const response = await app.inject({ method: "HEAD", url: "/" });

  expect(response.statusCode).toBe(HttpStatus.OK);
  expect(response.body).toBe("");
});

test("a missing file answers 404 with the Python error body", async () => {
  const app = await createApp({ staticDir: root });

  const response = await app.inject({ method: "GET", url: "/nope.js" });

  expect(response.statusCode).toBe(HttpStatus.NOT_FOUND);
  expect(response.json()).toEqual({ detail: "Not Found" });
});

test("an unknown API path stays a JSON 404, even with a static folder", async () => {
  const app = await createApp({ staticDir: root });

  const response = await app.inject({ method: "GET", url: "/api/nope" });

  expect(response.statusCode).toBe(HttpStatus.NOT_FOUND);
  expect(response.json()).toEqual({ detail: "Not Found" });
});

test("the API keeps working next to the static files", async () => {
  const app = await createApp({ version: "abc", staticDir: root });

  const response = await app.inject({ method: "GET", url: "/api/health" });

  expect(response.json()).toEqual({ status: "ok", version: "abc" });
});

test.each([
  "/../etc/passwd",
  "/%2e%2e/%2e%2e/etc/passwd",
  "/assets/..%2f..%2fetc%2fpasswd",
  "/link.txt",
  "/index.html%00.js",
])("%s never leaves the static folder", async (url) => {
  const app = await createApp({ staticDir: root });

  const response = await app.inject({ method: "GET", url });

  expect(response.statusCode).toBe(HttpStatus.NOT_FOUND);
  expect(response.body).not.toContain("secret");
  expect(response.body).not.toContain("root:");
});

test("a folder without index.html answers 404", async () => {
  const app = await createApp({ staticDir: root });

  const response = await app.inject({ method: "GET", url: "/assets/" });

  expect(response.statusCode).toBe(HttpStatus.NOT_FOUND);
});

test("without a static folder the root answers 404, as before", async () => {
  const app = await createApp();

  const response = await app.inject({ method: "GET", url: "/" });

  expect(response.statusCode).toBe(HttpStatus.NOT_FOUND);
});

test("STATIC_DIR in the environment turns the static files on, as in the Python backend", async () => {
  const app = await appFromEnv({ STATIC_DIR: root }, { startTelemetry: () => undefined });

  const response = await app.inject({ method: "GET", url: "/" });

  expect(response.statusCode).toBe(HttpStatus.OK);
});
