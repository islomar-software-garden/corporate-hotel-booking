import { mkdtemp, rm, writeFile } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join } from "node:path";

import Fastify from "fastify";
import { afterEach, expect, test } from "vitest";

import { createApp } from "../src/app.ts";
import { HttpStatus } from "../src/http-status.ts";
import { recordRouteMethods } from "../src/method-not-allowed.ts";

const folders: string[] = [];

afterEach(async () => {
  await Promise.all(
    folders.splice(0).map((folder) => rm(folder, { recursive: true, force: true })),
  );
});

async function staticFolder(): Promise<string> {
  const folder = await mkdtemp(join(tmpdir(), "chb-static-"));
  folders.push(folder);
  await writeFile(join(folder, "index.html"), "<!doctype html>");
  return folder;
}

test.each(["DELETE", "POST", "PUT", "PATCH", "OPTIONS"] as const)(
  "a known path answers %s with 405 and Allow, like the Python backend",
  async (method) => {
    const app = await createApp();

    const response = await app.inject({ method, url: "/api/health" });

    expect(response.statusCode).toBe(HttpStatus.METHOD_NOT_ALLOWED);
    expect(response.headers.allow).toBe("GET, HEAD");
    expect(response.json()).toEqual({ detail: "Method Not Allowed" });
  },
);

test("a 405 does not depend on the body or its content type", async () => {
  const app = await createApp();

  const response = await app.inject({
    method: "POST",
    url: "/api/health",
    headers: { "content-type": "application/x-unknown" },
    payload: "anything",
  });

  expect(response.statusCode).toBe(HttpStatus.METHOD_NOT_ALLOWED);
  expect(response.headers.allow).toBe("GET, HEAD");
});

test("HEAD of a known path still answers 200", async () => {
  const app = await createApp();

  const response = await app.inject({ method: "HEAD", url: "/api/health" });

  expect(response.statusCode).toBe(HttpStatus.OK);
});

test.each(["GET", "DELETE"] as const)(
  "an unknown API path still answers %s with the JSON 404",
  async (method) => {
    const app = await createApp();

    const response = await app.inject({ method, url: "/api/nope" });

    expect(response.statusCode).toBe(HttpStatus.NOT_FOUND);
    expect(response.json()).toEqual({ detail: "Not Found" });
  },
);

test("with the frontend build, a static path answers 405 to a write, like Python's StaticFiles", async () => {
  const app = await createApp({ staticDir: await staticFolder() });

  const write = await app.inject({ method: "DELETE", url: "/index.html" });
  const read = await app.inject({ method: "GET", url: "/" });

  expect(write.statusCode).toBe(HttpStatus.METHOD_NOT_ALLOWED);
  expect(write.headers.allow).toBe("GET, HEAD");
  expect(read.statusCode).toBe(HttpStatus.OK);
});

test("routes with parameters, in a prefixed plugin, list every method they serve in Allow", async () => {
  const app = Fastify();
  const routeMethods = recordRouteMethods(app);
  await app.register(
    async (bookings) => {
      bookings.get("/bookings/:id", async () => ({}));
      bookings.post("/bookings/:id", async () => ({}));
    },
    { prefix: "/api" },
  );
  routeMethods.answerUnservedMethods();

  const wrong = await app.inject({ method: "DELETE", url: "/api/bookings/42" });
  const served = await app.inject({ method: "POST", url: "/api/bookings/42" });

  expect(wrong.statusCode).toBe(HttpStatus.METHOD_NOT_ALLOWED);
  expect(wrong.headers.allow).toBe("GET, HEAD, POST");
  expect(served.statusCode).toBe(HttpStatus.OK);
});

test("with the frontend build, OPTIONS on a static path answers 405", async () => {
  const app = await createApp({ staticDir: await staticFolder() });

  const response = await app.inject({ method: "OPTIONS", url: "/assets/app.js" });

  expect(response.statusCode).toBe(HttpStatus.METHOD_NOT_ALLOWED);
  expect(response.headers.allow).toBe("GET, HEAD");
});
