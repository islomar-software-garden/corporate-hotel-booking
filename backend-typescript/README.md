<!-- START doctoc generated TOC please keep comment here to allow auto update -->
<!-- DON'T EDIT THIS SECTION, INSTEAD RE-RUN doctoc TO UPDATE -->
**Table of Contents** *generated with [DocToc](https://github.com/thlorenz/doctoc)*

- [TypeScript backend](#typescript-backend)
  - [Commands](#commands)
  - [Settings](#settings)
  - [Dependencies](#dependencies)
  - [Differences from the Python backend](#differences-from-the-python-backend)

<!-- END doctoc generated TOC please keep comment here to allow auto update -->

# TypeScript backend

Fastify, Zod and OpenTelemetry. It answers like the Python backend in `backend/`. The decisions are in
[ADR-8a8a](../docs/decisions/ADR-8a8a-two-backends-typescript-leads.md). It runs on Cloud Run as the service
`chb-typescript`, next to the Python service `chb`, and serves the same frontend build (CHB-229).
The image is the `typescript` target of the root `Dockerfile`; `.github/workflows/deploy.yml` deploys it.
Traces are off in production until the exporter authenticates to Google (`src/telemetry.ts`).

## Commands

Run them from the repository root:

```sh
make lint-backend-typescript
make test-backend-typescript
make test-backend-typescript FILE=tests/health.test.ts
```

Agents run them in the sandbox container: see the root [README](../README.md), "Sandbox container".

## Settings

| Variable                       | Default | Meaning                                                      |
| ------------------------------ | ------- | ------------------------------------------------------------ |
| `PORT`                         | 8080    | Port the server listens on                                   |
| `APP_VERSION`                  | `dev`   | Version in `/api/health` and in the traces                   |
| `MAX_REQUEST_BODY_BYTES`       | 65536   | A larger body gets 413                                       |
| `RATE_LIMIT_WRITES_PER_MINUTE` | 60      | More writes per client IP get 429 with `Retry-After`         |
| `TRUSTED_PROXY_HOPS`           | 1       | Proxies in front of the app that append to `X-Forwarded-For` |
| `GOOGLE_CLOUD_PROJECT`         | none    | Links log lines to Cloud Trace                               |
| `OTEL_EXPORTER_OTLP_ENDPOINT`  | none    | Where traces go. Without it, telemetry is off                |
| `STATIC_DIR`                   | none    | The frontend build to serve. Without it, only `/api` answers |

## Dependencies

- The OpenTelemetry SDK is pinned to 0.300.x, and `@fastify/otel` to 1.0.1, the last release that uses the same 0.300.x packages.
  `.github/dependabot.yml` holds both back. Move them together in one PR.
- `protobufjs` comes with the SDK. Its install script is denied in `package.json` (`allowScripts`).

## Differences from the Python backend

- Telemetry: traces only, and off on Cloud Run.
  No Google authentication for the export to telemetry.googleapis.com, no metrics, and no flush before the response ends (`backend/src/chb/telemetry.py`).
  Until the first one exists, `infra/gcp/cloud_run.tf` sets no `OTEL_EXPORTER_OTLP_ENDPOINT` for `chb-typescript`.
- No API documentation page.
