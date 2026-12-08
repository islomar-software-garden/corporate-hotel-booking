/** Named HTTP status codes, from Node's own list. Add a name here when the code needs it. */
import { STATUS_CODES } from "node:http";
import { constants } from "node:http2";

export const HttpStatus = {
  OK: constants.HTTP_STATUS_OK,
  FOUND: constants.HTTP_STATUS_FOUND,
  NOT_MODIFIED: constants.HTTP_STATUS_NOT_MODIFIED,
  BAD_REQUEST: constants.HTTP_STATUS_BAD_REQUEST,
  NOT_FOUND: constants.HTTP_STATUS_NOT_FOUND,
  METHOD_NOT_ALLOWED: constants.HTTP_STATUS_METHOD_NOT_ALLOWED,
  CONFLICT: constants.HTTP_STATUS_CONFLICT,
  PAYLOAD_TOO_LARGE: constants.HTTP_STATUS_PAYLOAD_TOO_LARGE,
  TOO_MANY_REQUESTS: constants.HTTP_STATUS_TOO_MANY_REQUESTS,
  INTERNAL_SERVER_ERROR: constants.HTTP_STATUS_INTERNAL_SERVER_ERROR,
} as const;

/** The standard phrase of a status, for example "Not Found". */
export function reasonPhrase(status: number): string {
  return STATUS_CODES[status] ?? "Unknown";
}

/** A standard client or server error status. */
export function isErrorStatus(status: number): boolean {
  return status >= HttpStatus.BAD_REQUEST && status in STATUS_CODES;
}

export function isServerError(status: number): boolean {
  return status >= HttpStatus.INTERNAL_SERVER_ERROR;
}
