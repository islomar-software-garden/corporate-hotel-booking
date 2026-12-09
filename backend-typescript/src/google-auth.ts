/**
 * Google authentication for OTLP exports to telemetry.googleapis.com, with no extra dependency.
 *
 * On Cloud Run the runtime service account's access token comes from the metadata server, as
 * google-auth-library's `Compute` client gets it: GET
 * `http://metadata.google.internal/computeMetadata/v1/instance/service-accounts/default/token`
 * with `Metadata-Flavor: Google`; the answer holds `access_token` and `expires_in` in seconds.
 * The Python backend gets the same token through `google.auth.default()`.
 * Outside Google Cloud there is no metadata server: the headers stay empty and the export fails
 * with 401, which the flush's breaker absorbs. Local runs send to Grafana, with no token.
 */
export const METADATA_TOKEN_URL =
  "http://metadata.google.internal/computeMetadata/v1/instance/service-accounts/default/token";

/** A token is renewed this long before it expires, so an export never carries an expired one. */
const RENEW_BEFORE_MS = 60_000;
/** The metadata server answers in milliseconds; this bounds a hang on a machine without one. */
const TOKEN_TIMEOUT_MS = 1_000;

export function usesGoogleAuth(endpoint: string): boolean {
  let url: URL;
  try {
    url = new URL(endpoint);
  } catch {
    return false;
  }
  // https only: the token must never travel in clear text.
  const host = url.hostname;
  return (
    url.protocol === "https:" && (host === "googleapis.com" || host.endsWith(".googleapis.com"))
  );
}

interface TokenOptions {
  tokenUrl?: string;
  now?: () => number;
}

interface Token {
  header: string;
  expiresAt: number;
}

/**
 * An OTLP `headers` factory. It never throws: the exporter calls it before each export.
 * Concurrent exports share one token request.
 */
export function metadataTokenHeaders({
  tokenUrl = METADATA_TOKEN_URL,
  now = Date.now,
}: TokenOptions = {}): () => Promise<Record<string, string>> {
  let token: Token | undefined;
  let pending: Promise<Token | undefined> | undefined;

  async function fetchToken(): Promise<Token | undefined> {
    try {
      const response = await fetch(tokenUrl, {
        headers: { "Metadata-Flavor": "Google" },
        signal: AbortSignal.timeout(TOKEN_TIMEOUT_MS),
      });
      if (!response.ok) return undefined;
      const body = (await response.json()) as { access_token?: unknown; expires_in?: unknown };
      if (typeof body.access_token !== "string" || typeof body.expires_in !== "number")
        return undefined;
      return {
        header: `Bearer ${body.access_token}`,
        expiresAt: now() + body.expires_in * 1000,
      };
    } catch {
      return undefined;
    }
  }

  return async () => {
    if (token === undefined || now() >= token.expiresAt - RENEW_BEFORE_MS) {
      pending ??= fetchToken().finally(() => {
        pending = undefined;
      });
      token = (await pending) ?? token;
    }
    return token !== undefined && now() < token.expiresAt ? { Authorization: token.header } : {};
  };
}
