import type { ErrorCode } from "./errors";
import { ApiError, isRecord, optionalTrace } from "./errors";

// Longer than the proxies wait, so that their answer still arrives.
export const REQUEST_TIMEOUT_MS = 135_000;

function retryAfter(response: Response, error: unknown): number | undefined {
  const value = response.headers.get("Retry-After");
  if (value) {
    const seconds = /^\d+(?:\.\d+)?$/.test(value)
      ? Number(value)
      : (Date.parse(value) - Date.now()) / 1000;
    if (Number.isFinite(seconds) && seconds >= 0) return Math.ceil(seconds);
  }
  if (
    isRecord(error) &&
    typeof error.retry_after_seconds === "number" &&
    Number.isSafeInteger(error.retry_after_seconds) &&
    error.retry_after_seconds >= 0
  )
    return error.retry_after_seconds;
  // A response can contain several APISIX rule counters. Wait for all of the
  // advertised windows rather than assuming the last header is the rejected one.
  const resets: number[] = [];
  response.headers.forEach((entry, name) => {
    if (
      /^x-(?:[\w-]+-)?ratelimit-reset$/i.test(name) &&
      /^\d+(?:\.\d+)?$/.test(entry)
    ) {
      const seconds = Number(entry);
      if (Number.isFinite(seconds)) resets.push(seconds);
    }
  });
  return resets.length ? Math.ceil(Math.max(...resets)) : undefined;
}

export const currentPage = { Accept: "application/json; depositar-fields=1" };

export function requestId(response: Response) {
  const id = response.headers.get("X-Request-ID") ?? "";
  return /^[a-f0-9]{32}$/.test(id) ? id : undefined;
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
  const timeout = AbortSignal.timeout(timeoutMs);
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
    signal: signal ? AbortSignal.any([signal, timeout]) : timeout,
  });
  if (!response.ok) {
    const value: unknown = await response.json().catch(() => null);
    const error = isRecord(value) ? value.error : undefined;
    const code = isRecord(error) ? error.code : undefined;
    const hasErrorCode = typeof code === "string";
    const retryDate = response.headers.get("Retry-After") ?? "";
    const until =
      response.status === 503 &&
      code === "public_entry_maintenance" &&
      /^[A-Z][a-z]{2}, /.test(retryDate)
        ? Date.parse(retryDate)
        : NaN;
    throw new ApiError(
      response.status,
      hasErrorCode ? (code as ErrorCode) : "unavailable",
      retryAfter(response, error),
      optionalTrace(value),
      hasErrorCode,
      Number.isFinite(until) ? until : undefined,
      requestId(response),
      response.headers.get("X-Depositar-Turn-Charged") === "1",
    );
  }
  return response;
}

export async function request<T>(
  path: string,
  body?: unknown,
  token?: string,
  method = "POST",
  timeoutMs = REQUEST_TIMEOUT_MS,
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
