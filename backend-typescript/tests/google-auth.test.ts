import { once } from "node:events";
import { createServer, type IncomingHttpHeaders, type Server } from "node:http";
import type { AddressInfo } from "node:net";

import { OTLPTraceExporter } from "@opentelemetry/exporter-trace-otlp-proto";
import { SimpleSpanProcessor, TracerProvider } from "@opentelemetry/sdk-trace";
import { afterEach, expect, test } from "vitest";

import { metadataTokenHeaders, usesGoogleAuth } from "../src/google-auth.ts";

const servers: Server[] = [];
afterEach(async () => {
  await Promise.all(servers.splice(0).map((server) => new Promise((done) => server.close(done))));
});

async function serve(handler: Parameters<typeof createServer>[1]): Promise<string> {
  const server = createServer(handler);
  servers.push(server);
  server.listen(0, "127.0.0.1");
  await once(server, "listening");
  return `http://127.0.0.1:${(server.address() as AddressInfo).port}`;
}

/** A fake metadata server: one token per call, counted. */
async function metadataServer(expiresIn = 3599) {
  const calls: IncomingHttpHeaders[] = [];
  const url = await serve((request, response) => {
    calls.push(request.headers);
    response.setHeader("content-type", "application/json");
    response.end(
      JSON.stringify({
        access_token: `token-${calls.length}`,
        expires_in: expiresIn,
        token_type: "Bearer",
      }),
    );
  });
  return { url, calls };
}

test("only googleapis.com endpoints use Google authentication", () => {
  expect(usesGoogleAuth("https://telemetry.googleapis.com")).toBe(true);
  expect(usesGoogleAuth("https://googleapis.com")).toBe(true);
  expect(usesGoogleAuth("http://lgtm:4318")).toBe(false);
  expect(usesGoogleAuth("https://googleapis.com.evil.example")).toBe(false);
  expect(usesGoogleAuth("http://telemetry.googleapis.com")).toBe(false);
});

test("the OTLP request carries the runtime identity's token from the metadata server", async () => {
  const metadata = await metadataServer();
  const received: IncomingHttpHeaders[] = [];
  const collector = await serve((request, response) => {
    received.push(request.headers);
    request.resume();
    request.on("end", () => response.end());
  });
  const exporter = new OTLPTraceExporter({
    url: `${collector}/v1/traces`,
    headers: metadataTokenHeaders({ tokenUrl: metadata.url }),
  });
  const provider = new TracerProvider({
    spanProcessors: [new SimpleSpanProcessor({ exporter })],
  });

  provider.getTracer("test").startSpan("request").end();
  await provider.forceFlush();
  await provider.shutdown();

  expect(metadata.calls[0]?.["metadata-flavor"]).toBe("Google");
  expect(received[0]?.["authorization"]).toBe("Bearer token-1");
});

test("a token is reused until shortly before it expires", async () => {
  const metadata = await metadataServer(3599);
  let now = 0;
  const headers = metadataTokenHeaders({ tokenUrl: metadata.url, now: () => now });

  expect(await headers()).toEqual({ Authorization: "Bearer token-1" });
  now = 3_000_000; // 50 minutes later
  expect(await headers()).toEqual({ Authorization: "Bearer token-1" });
  now = 3_560_000; // under a minute left
  expect(await headers()).toEqual({ Authorization: "Bearer token-2" });
});

test("concurrent exports share one token request", async () => {
  const metadata = await metadataServer();
  const headers = metadataTokenHeaders({ tokenUrl: metadata.url });

  await Promise.all([headers(), headers(), headers()]);

  expect(metadata.calls).toHaveLength(1);
});

test("without a metadata server the headers are empty: the export fails, the app does not", async () => {
  const broken = await serve((_request, response) => {
    response.statusCode = 500;
    response.end();
  });

  expect(await metadataTokenHeaders({ tokenUrl: broken })()).toEqual({});
});

test("a failed renewal keeps the old token until it expires, then sends none", async () => {
  let calls = 0;
  const flaky = await serve((_request, response) => {
    calls += 1;
    if (calls > 1) {
      response.statusCode = 500;
      response.end();
      return;
    }
    response.setHeader("content-type", "application/json");
    response.end(JSON.stringify({ access_token: "first", expires_in: 3599, token_type: "Bearer" }));
  });
  let now = 0;
  const headers = metadataTokenHeaders({ tokenUrl: flaky, now: () => now });

  expect(await headers()).toEqual({ Authorization: "Bearer first" });
  now = 3_560_000; // renewal due, and it fails
  expect(await headers()).toEqual({ Authorization: "Bearer first" });
  now = 3_600_000; // expired
  expect(await headers()).toEqual({});
});
