/**
 * The frontend build, served like the Python backend's `StaticFiles(html=True)` (CHB-229).
 *
 * No dependency: the build is a handful of small files. A path is decoded once, must stay inside
 * the folder after resolving symbolic links, and must name a regular file. A folder serves its
 * index.html. Anything else falls through to the JSON 404. Paths under /api never reach here.
 * Hashed files under /assets/ are cached for a year; the rest is revalidated with Last-Modified.
 */
import type { Stats } from "node:fs";
import { readFile, realpath, stat } from "node:fs/promises";
import { extname, join, resolve, sep } from "node:path";

import type { FastifyInstance, FastifyReply, FastifyRequest } from "fastify";

import { HttpStatus } from "./http-status.ts";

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
  ".woff": "font/woff",
  ".woff2": "font/woff2",
  ".jpg": "image/jpeg",
  ".jpeg": "image/jpeg",
  ".gif": "image/gif",
  ".avif": "image/avif",
  ".webmanifest": "application/manifest+json",
  ".wasm": "application/wasm",
  ".txt": "text/plain; charset=utf-8",
};
// Vite puts a content hash in every file name under assets/: a cached copy never goes stale.
const HASHED_PREFIX = "/assets/";
const ONE_YEAR_SECONDS = 31_536_000;
const API_PREFIX = "/api/";

interface Found {
  path: string;
  stats: Stats;
}

/** The real path and stats of a regular file inside `root` for this URL path, or undefined. */
async function fileFor(root: string, urlPath: string): Promise<Found | undefined> {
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
    const stats = await stat(real);
    return stats.isFile() ? { path: real, stats } : undefined;
  } catch {
    return undefined;
  }
}

export async function serveStaticFiles(app: FastifyInstance, staticDir: string): Promise<void> {
  const root = await realpath(staticDir);
  const handler = async (request: FastifyRequest, reply: FastifyReply) => {
    const urlPath = request.url.split("?", 1)[0] ?? "/";
    const found = urlPath.startsWith(API_PREFIX) ? undefined : await fileFor(root, urlPath);
    if (found === undefined) return reply.callNotFound();
    const type = CONTENT_TYPES[extname(found.path).toLowerCase()] ?? "application/octet-stream";
    // Whole seconds: HTTP dates have no milliseconds.
    const modified = new Date(Math.floor(found.stats.mtimeMs / 1000) * 1000);
    reply
      .type(type)
      .header("last-modified", modified.toUTCString())
      .header(
        "cache-control",
        urlPath.startsWith(HASHED_PREFIX)
          ? `public, max-age=${ONE_YEAR_SECONDS}, immutable`
          : "no-cache",
      );
    const since = Date.parse(request.headers["if-modified-since"] ?? "");
    if (!Number.isNaN(since) && modified.getTime() <= since)
      return reply.code(HttpStatus.NOT_MODIFIED).send();
    try {
      return reply.send(await readFile(found.path));
    } catch {
      // Gone between the check and the read (a redeploy of the folder): a 404, not a 500.
      return reply.removeHeader("last-modified").removeHeader("cache-control").callNotFound();
    }
  };
  app.get("/", handler);
  app.get("/*", handler);
}
