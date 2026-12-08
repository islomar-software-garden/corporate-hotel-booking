/**
 * A known path with a method it does not serve answers 405 with `Allow`, like the Python backend
 * (CHB-260, RFC 9110 sections 15.5.6 and 10.2.1). Fastify answers 404 there by default, and its
 * `hasRoute` and `findRoute` take a route pattern, not a request URL. So every route records its
 * methods through `onRoute`, and `answerUnservedMethods` adds, for each path, one route for the
 * other methods. It answers in `onRequest`, before any body is parsed: the content type of a
 * body sent with a wrong method cannot turn the 405 into a 415.
 */
import type { FastifyInstance, HTTPMethods } from "fastify";

import { HttpStatus, reasonPhrase } from "./http-status.ts";

/** Call before the first route: it records the methods of every route registered after it. */
export function recordRouteMethods(app: FastifyInstance): Map<string, Set<string>> {
  const methods = new Map<string, Set<string>>();
  app.addHook("onRoute", (route) => {
    const served = methods.get(route.url) ?? new Set<string>();
    for (const method of [route.method].flat()) served.add(method.toUpperCase());
    methods.set(route.url, served);
  });
  return methods;
}

/** Call after the last route. */
export function answerUnservedMethods(
  app: FastifyInstance,
  served: Map<string, Set<string>>,
): void {
  for (const [url, methods] of [...served]) {
    const allow = [...methods].sort(byUsualOrder).join(", ");
    const others = app.supportedMethods.filter((method) => !methods.has(method)) as HTTPMethods[];
    if (others.length === 0) continue;
    app.route({
      method: others,
      url,
      onRequest: async (_request, reply) =>
        reply
          .code(HttpStatus.METHOD_NOT_ALLOWED)
          .header("allow", allow)
          .send({ detail: reasonPhrase(HttpStatus.METHOD_NOT_ALLOWED) }),
      handler: async () => undefined,
    });
  }
}

const USUAL_ORDER = ["GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"];

function byUsualOrder(a: string, b: string): number {
  const rank = (method: string) => {
    const index = USUAL_ORDER.indexOf(method);
    return index === -1 ? USUAL_ORDER.length : index;
  };
  return rank(a) - rank(b) || a.localeCompare(b);
}
