/**
 * The frontend build, served like the Python backend's `StaticFiles(html=True)` (CHB-229).
 *
 * No dependency: the build is a handful of small files. A path is decoded once, must stay inside
 * the folder after resolving symbolic links, and must name a regular file. A folder serves its
 * index.html. Anything else falls through to the JSON 404. Paths under /api never reach here.
 */
import { readFile, realpath, stat } from "node:fs/promises";
import { extname, join, resolve, sep } from "node:path";

import type { FastifyInstance, FastifyReply, FastifyRequest } from "fastify";

const CONTENT_TYPES: Readonly<Record<string, string>> = {
  ".html": "text/html; charset=utf-8",
  ".js": "text/javascript; charset=utf-8",
  ".mjs": "text/javascript; charset=utf-8",
  ".css": "text/css; charset=utf-8",
  ".json": "application/json",
  ".map": "application/json",
  ".svg": "image/svg+xml",
  ".png": "image/png",
  ".ico": "image/x-icon",
  ".webp": "image/webp",
  ".woff2": "font/woff2",
  ".txt": "text/plain; charset=utf-8",
};
const API_PREFIX = "/api/";

/** The real path of a regular file inside `root` for this URL path, or undefined. */
async function fileFor(root: string, urlPath: string): Promise<string | undefined> {
  let decoded: string;
  try {
    decoded = decodeURIComponent(urlPath);
  } catch {
    return undefined;
  }
  if (decoded.includes("\0")) return undefined;
  let candidate = resolve(root, `.${decoded}`);
  if (candidate !== root && !candidate.startsWith(root + sep)) return undefined;
  try {
    if ((await stat(candidate)).isDirectory()) candidate = join(candidate, "index.html");
    const real = await realpath(candidate);
    if (!real.startsWith(root + sep)) return undefined;
    return (await stat(real)).isFile() ? real : undefined;
  } catch {
    return undefined;
  }
}

export async function serveStaticFiles(app: FastifyInstance, staticDir: string): Promise<void> {
  const root = await realpath(staticDir);
  const handler = async (request: FastifyRequest, reply: FastifyReply) => {
    const urlPath = request.url.split("?", 1)[0] ?? "/";
    const file = urlPath.startsWith(API_PREFIX) ? undefined : await fileFor(root, urlPath);
    if (file === undefined) return reply.callNotFound();
    const type = CONTENT_TYPES[extname(file).toLowerCase()] ?? "application/octet-stream";
    return reply.type(type).send(await readFile(file));
  };
  app.get("/", handler);
  app.get("/*", handler);
}
