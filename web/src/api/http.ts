import type { ErrorCode } from "./errors";
import { ApiError, isRecord, optionalTrace } from "./errors";

// Allow five seconds for the outer proxy's 140 s reply to reach the page.
// Recovery can then check the result while the 150 s lease is still live.
export const REQUEST_TIMEOUT_MS = 145_000;

function httpDate(value: string) {
  // Date.parse also accepts numbers and other strings that aren't HTTP dates.
  return /^[a-z]{3,}(?:, | [a-z]{3} )/i.test(value) ? Date.parse(value) : NaN;
}

function retryAfter(response: Response, value: string, until: number) {
  const date = httpDate(response.headers.get("Date") ?? "");
  const seconds = /^\d+(?:\.\d+)?$/.test(value)
    ? Number(value)
    : (until - (Number.isFinite(date) ? date : Date.now())) / 1000;
  return Number.isFinite(seconds) ? Math.max(0, Math.ceil(seconds)) : undefined;
}

// Remove after 2027-03-31: an older server leaves out fields without it.
export const currentPage = { Accept: "application/json; depositar-fields=1" };

export function requestId(response: Response) {
  const id = response.headers.get("X-Request-ID") ?? "";
  return /^[a-f0-9]{32}$/.test(id) ? id : undefined;
}

function requestSignal(timeoutMs: number, signal?: AbortSignal) {
  const timeout = AbortSignal.timeout(timeoutMs);
  if (!signal) return timeout;
  if (typeof AbortSignal.any === "function")
    return AbortSignal.any([signal, timeout]);
  if (signal.aborted) return signal;
  if (timeout.aborted) return timeout;

  // Fetch still needs both signals while the caller reads the body.
  const controller = new AbortController();
  function forward(this: AbortSignal) {
    signal?.removeEventListener("abort", forward);
    timeout.removeEventListener("abort", forward);
    controller.abort(this.reason);
  }
  signal.addEventListener("abort", forward);
  timeout.addEventListener("abort", forward);
  return controller.signal;
}

export async function fetchApi(
  path: string,
  body: unknown,
  token: string | undefined,
  method: string,
  timeoutMs: number,
  headers?: Record<string, string>,
  signal?: AbortSignal,
): Promise<Response> {
  const response = await fetch(path, {
    method,
    credentials: "same-origin",
    cache: "no-store",
    redirect: "error",
    headers: {
      ...headers,
      ...(body !== undefined ? { "Content-Type": "application/json" } : {}),
      ...(token ? { Authorization: `Bearer ${token}` } : {}),
    },
    ...(body !== undefined ? { body: JSON.stringify(body) } : {}),
    signal: requestSignal(timeoutMs, signal),
  });
  if (!response.ok) {
    const value: unknown = await response.json().catch(() => null);
    const error = isRecord(value) ? value.error : undefined;
    const code = isRecord(error) ? error.code : undefined;
    const hasErrorCode = typeof code === "string";
    const retryDate = response.headers.get("Retry-After") ?? "";
    const until = httpDate(retryDate);
    const maintenance =
      response.status === 503 && code === "public_entry_maintenance";
    throw new ApiError(
      response.status,
      hasErrorCode ? (code as ErrorCode) : "unavailable",
      retryAfter(response, retryDate, until),
      optionalTrace(value),
      hasErrorCode,
      maintenance && Number.isFinite(until) ? until : undefined,
      requestId(response),
      response.headers.get("X-Depositar-Turn-Charged") === "1",
    );
  }
  return response;
}

export async function request<T>(
  path: string,
  body: unknown,
  token: string | undefined,
  method: string,
  timeoutMs: number,
  signal?: AbortSignal,
): Promise<T> {
  const response = await fetchApi(
    path,
    body,
    token,
    method,
    timeoutMs,
    undefined,
    signal,
  );
  if (response.status === 204) return null as T;
  return response.json() as Promise<T>;
}
