import { expect, test } from "vitest";

import { createApp } from "../src/app.ts";
import { HttpStatus } from "../src/http-status.ts";

test("health reports ok and the version, like the Python backend", async () => {
  const app = await createApp({ version: "abc123" });

  const response = await app.inject({ method: "GET", url: "/api/health" });

  expect(response.statusCode).toBe(HttpStatus.OK);
  expect(response.headers["content-type"]).toMatch(/^application\/json/);
  expect(response.json()).toEqual({ status: "ok", version: "abc123" });
});

test("the version is dev when none is given", async () => {
  const app = await createApp();

  const response = await app.inject({ method: "GET", url: "/api/health" });

  expect(response.json()).toEqual({ status: "ok", version: "dev" });
});

test("an unknown path answers 404 with the Python error body", async () => {
  const app = await createApp();

  const response = await app.inject({ method: "GET", url: "/api/nope" });

  expect(response.statusCode).toBe(HttpStatus.NOT_FOUND);
  expect(response.json()).toEqual({ detail: "Not Found" });
});
