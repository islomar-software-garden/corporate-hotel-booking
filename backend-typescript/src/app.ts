/** Fastify application: the JSON API under /api and, with a static folder, the frontend build. It answers like the Python backend (ADR-8a8a). */
import {
  serializerCompiler,
  validatorCompiler,
  type ZodTypeProvider,
} from "@fastify/type-provider-zod";
import Fastify, { type FastifyError, type FastifyServerOptions } from "fastify";
import { z } from "zod";

import { HttpStatus, isErrorStatus, isServerError, reasonPhrase } from "./http-status.ts";
import { answerUnservedMethods, recordRouteMethods } from "./method-not-allowed.ts";
import { DEFAULT_LIMITS, limitWrites, type RequestLimits } from "./request-limits.ts";
import { addSecurityHeaders } from "./security-headers.ts";
import { serveStaticFiles } from "./static-files.ts";
import { HEALTH_PATH, type Telemetry } from "./telemetry.ts";

const Health = z.object({ status: z.string(), version: z.string() });

export interface AppOptions {
  version?: string;
  limits?: RequestLimits;
  telemetry?: Telemetry | undefined;
  logger?: NonNullable<FastifyServerOptions["logger"]>;
  /** The frontend build (STATIC_DIR). Without it, only the API answers. */
  staticDir?: string | undefined;
}

export async function createApp({
  version = "dev",
  limits = DEFAULT_LIMITS,
  telemetry,
  logger = false,
  staticDir,
}: AppOptions = {}) {
  const app = Fastify({
    logger,
    bodyLimit: limits.maxBodyBytes,
  }).withTypeProvider<ZodTypeProvider>();
  app.setValidatorCompiler(validatorCompiler);
  app.setSerializerCompiler(serializerCompiler);
  const routeMethods = recordRouteMethods(app);

  app.setNotFoundHandler((_request, reply) =>
    reply.code(HttpStatus.NOT_FOUND).send({ detail: reasonPhrase(HttpStatus.NOT_FOUND) }),
  );
  app.setErrorHandler<FastifyError>((error, request, reply) => {
    if (error.code === "FST_ERR_CTP_BODY_TOO_LARGE") {
      return reply
        .code(HttpStatus.PAYLOAD_TOO_LARGE)
        .send({ detail: `Request body is larger than ${limits.maxBodyBytes} bytes.` });
    }
    const thrown = error.statusCode ?? HttpStatus.INTERNAL_SERVER_ERROR;
    const status = isErrorStatus(thrown) ? thrown : HttpStatus.INTERNAL_SERVER_ERROR;
    if (isServerError(status)) request.log.error(error);
    // Never `error.message`: a plugin or a dependency can put internal detail in it.
    return reply.code(status).send({ detail: reasonPhrase(status) });
  });

  if (telemetry !== undefined) {
    await app.register(telemetry.plugin);
    app.addHook("onClose", () => telemetry.shutdown());
  }
  // Before the limits: their error responses carry the security headers too.
  await addSecurityHeaders(app);
  await limitWrites(app, limits);

  // Health checks run every few seconds: `warn` drops their request lines from the logs.
  app.get(
    HEALTH_PATH,
    { logLevel: "warn", schema: { response: { [HttpStatus.OK]: Health } } },
    async () => ({
      status: "ok",
      version,
    }),
  );
  if (staticDir !== undefined) await serveStaticFiles(app, staticDir);
  answerUnservedMethods(app, routeMethods);

  return app;
}
