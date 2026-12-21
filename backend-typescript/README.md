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

Fastify, Zod and OpenTelemetry. It answers like the Python backend in [`backend/`](../backend/). The decisions are in
[ADR-8a8a](../docs/decisions/ADR-8a8a-two-backends-typescript-leads.md). It runs on Cloud Run as the service
`chb-typescript`, next to the Python service `chb`, and serves the same frontend build ([CHB-229](https://islomar.atlassian.net/browse/CHB-229)).
The image is the `typescript` target of the root `Dockerfile`; [`.github/workflows/deploy.yml`](../.github/workflows/deploy.yml) deploys it.
Traces and metrics go to Google's Telemetry API in production, like the Python backend's ([`src/telemetry.ts`](src/telemetry.ts), [CHB-261](https://islomar.atlassian.net/browse/CHB-261)).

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
| `APP_VERSION`                  | `dev`   | Version in `/api/health` and in the telemetry                |
| `MAX_REQUEST_BODY_BYTES`       | 65536   | A larger body gets 413                                       |
| `RATE_LIMIT_WRITES_PER_MINUTE` | 60      | More writes per client IP get 429 with `Retry-After`         |
| `TRUSTED_PROXY_HOPS`           | 1       | Proxies in front of the app that append to `X-Forwarded-For` |
| `GOOGLE_CLOUD_PROJECT`         | none    | Links log lines to Cloud Trace                               |
| `OTEL_EXPORTER_OTLP_ENDPOINT`  | none    | Where traces and metrics go. Without it, telemetry is off    |
| `GOOGLE_CLOUD_REGION`          | none    | Required for metrics on telemetry.googleapis.com             |
| `OTEL_METRIC_EXPORT_INTERVAL`  | 60000   | Milliseconds between metric exports                          |
| `STATIC_DIR`                   | none    | The frontend build to serve. Without it, only `/api` answers |

## Dependencies

- The OpenTelemetry SDK is pinned to 0.300.x, and `@fastify/otel` to 1.0.1, the last release that uses the same 0.300.x packages.
  The OTLP proto exporters, `sdk-metrics` and `core` are direct dependencies at the versions the SDK already installs.
  [`.github/dependabot.yml`](../.github/dependabot.yml) holds both back. Move them together in one PR.
- `protobufjs` comes with the SDK. Its install script is denied in [`package.json`](package.json) (`allowScripts`).

## Differences from the Python backend

- Google authentication only through the metadata server, so only on Google Cloud: no extra dependency ([`src/google-auth.ts`](src/google-auth.ts)).
  Python's `google.auth.default()` also accepts local credentials.
- No log export over OTLP (`OTEL_LOGS_EXPORTER`): logs reach Cloud Logging from stdout.
- A 404's span ends after its response, so it goes out with the next flush.
- No API documentation page.
