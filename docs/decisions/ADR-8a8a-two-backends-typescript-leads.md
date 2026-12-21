<!-- START doctoc generated TOC please keep comment here to allow auto update -->
<!-- DON'T EDIT THIS SECTION, INSTEAD RE-RUN doctoc TO UPDATE -->
**Table of Contents** *generated with [DocToc](https://github.com/thlorenz/doctoc)*

- [ADR-8a8a: Two backends, TypeScript leads](#adr-8a8a-two-backends-typescript-leads)
  - [Context](#context)
  - [Decision](#decision)
  - [Alternatives rejected](#alternatives-rejected)
  - [Consequences](#consequences)
  - [Open](#open)

<!-- END doctoc generated TOC please keep comment here to allow auto update -->

# ADR-8a8a: Two backends, TypeScript leads

- Status: accepted
- Date: 2026-11-20

## Context

[ADR-af5b](ADR-af5b-stack-and-monorepo.md) says one backend, in Python with FastAPI.
On 2026-11-20 the human decided to build a second backend in TypeScript next to the Python one.
The goals are to compare the two stacks on the same kata and to learn backend TypeScript.
This record supersedes the backend part of [ADR-af5b](ADR-af5b-stack-and-monorepo.md) (the "Backend" line and the one-container line).
It extends the repository layout line of [ADR-af5b](ADR-af5b-stack-and-monorepo.md) with [`backend-typescript/`](../../backend-typescript/); [`backend/`](../../backend/) becomes `backend-python/` later.
The Python backend's tooling in [ADR-af5b](ADR-af5b-stack-and-monorepo.md) stays.
It also supersedes the frontend formatter choice of [ADR-af5b](ADR-af5b-stack-and-monorepo.md): oxfmt replaces Prettier.
It supersedes the "one service" count of [ADR-d5e6](ADR-d5e6-deploy-on-cloud-run.md): there are two Cloud Run services.
The rest of the frontend, end-to-end and [`factory/`](../../factory/) parts of [ADR-af5b](ADR-af5b-stack-and-monorepo.md) stay.
Its end-to-end line (Playwright against the production container) now applies to both backend containers.

## Decision

- Two backends live in this repository.
  The new one is [`backend-typescript/`](../../backend-typescript/).
  The current [`backend/`](../../backend/) (Python) becomes `backend-python/` in a separate ticket, after the repository transfer.
  Until then the Python backend stays in [`backend/`](../../backend/).
- Both backends run in production as separate Cloud Run services, with two URLs.
  Python keeps the current URL.
  Both serve the same frontend build.
  Each service keeps `max-instances=1` and scales to zero, as in [ADR-d5e6](ADR-d5e6-deploy-on-cloud-run.md).
  In-memory storage and in-app rate limiting rely on one instance.
  The TypeScript backend goes to production as soon as its code exists.
- TypeScript leads, Python follows.
  An API change is one PR that changes the OpenAPI contract and the TypeScript backend.
  Python follows in its own ticket.
- One OpenAPI contract file, which both backends implement.
  One shared e2e suite runs against both.
  An "expected to fail on Python" list records the gap.
  The list only shrinks.
- Storage is in-memory for now, behind the same repository interface as the Python backend.
  The TypeScript structure mirrors the Python structure.
  A shared database is a later decision.
- TypeScript stack:
  - Node.js LTS.
  - Fastify with the official `@fastify/type-provider-zod`, and Zod.
  - Vitest for tests.
  - oxlint for linting.
  - oxfmt for formatting. The frontend adopts oxfmt too.
  - rolldown for the build.
  - `tsc --strict` for type checking.
  - npm, with the 7-day release-age cooldown.
  - `@fastify/otel` with the OpenTelemetry SDK pinned to 0.300.x.
- Rate limiting stays in each app for now (`@fastify/rate-limit` in the TypeScript backend).
  Edge rate limiting is a later decision.

## Alternatives rejected

- A separate repository for the TypeScript backend: the contract, the e2e suite and the factory are shared, and one PR must change contract and code together.
- NestJS: the human asked to check it before choosing.
  `nestjs-zod` 5.6.0 declares peers `@nestjs/common` `^10 || ^11`, and `@nestjs/core` is at 12.6.3 on the npm registry (checked 2026-12-01).
  The ticket also cites a gap in the OpenTelemetry instrumentation for NestJS 12.
  That second gap is not verified here.
- Hono: the ticket gives the reason that rate limiting would rely on a third-party limiter while limits stay in the app.
  Fastify has the official `@fastify/rate-limit`.

## Consequences

- Every library above exists on the npm registry and has a release in the last two months (checked 2026-12-01).
  Latest versions: `fastify` 5.12.8, `@fastify/type-provider-zod` 1.0.3, `zod` 4.6.7, `vitest` 5.1.2, `oxlint` 1.96.0.
  Also `oxfmt` 0.81.0, `rolldown` 1.3.4, `typescript` 7.0.2, `@fastify/otel` 1.0.2, `@fastify/rate-limit` 11.3.0.
  `@opentelemetry/sdk-node` has a 0.300.0 release. Its latest is 0.301.2.
- Agents and reviewers read this record for the backend choice.
  [ADR-af5b](ADR-af5b-stack-and-monorepo.md) keeps its other decisions.
- Two services double the deploy and monitoring work, and the auth setup must cover two URLs (see Open).
  The Python backend can lag the contract.
- [CHB-226](https://islomar.atlassian.net/browse/CHB-226) builds the TypeScript walking skeleton from this record.

## Open

- The frontend's move from Prettier to oxfmt ([`frontend/package.json`](../../frontend/package.json), the Makefile, [README.md](../../README.md)) is a separate ticket, not yet created.
- When to move the OpenTelemetry SDK off 0.300.x.
  Checked in [CHB-226](https://islomar.atlassian.net/browse/CHB-226) (2026-12-02): `@fastify/otel` 1.0.1 depends on `@opentelemetry/instrumentation` `^0.300.0`, and its tests pass with SDK 0.300.0.
  `@fastify/otel` 1.0.2 depends on `^0.301.0`, so it is held back too.
  The SDK and `@fastify/otel` move together, in one PR ([`.github/dependabot.yml`](../../.github/dependabot.yml)).
  Why the human chose 0.300.x is still not recorded.
- The Node.js LTS version and the place of its version file ([CHB-226](https://islomar.atlassian.net/browse/CHB-226) says "same version file as the frontend").
- Where the contract file and the "expected to fail on Python" list live, and how the e2e suite selects its target backend.
- A shared database: when, which one, and how the schema is changed.
- Edge rate limiting: when and where.
- Two production URLs and authentication: the authorized domains and origins of [ADR-50e4](ADR-50e4-authentication-with-identity-platform.md) must cover both URLs.
- Two production URLs and monitoring: the uptime check, SLO and alert policies of [ADR-c17d](ADR-c17d-observability-with-opentelemetry.md) exist per service.
- The rename of [`backend/`](../../backend/) to `backend-python/`: a separate ticket.
- The Hono reason (third-party rate limiter) and the NestJS 12 OpenTelemetry gap come from the ticket and are not verified.
