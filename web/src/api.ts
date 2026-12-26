// The session token lives in sessionStorage only: never in a URL, never in localStorage.
const KEY = "pilot.session";

export const token = {
  get: () => sessionStorage.getItem(KEY),
  set: (value: string) => sessionStorage.setItem(KEY, value),
  clear: () => sessionStorage.removeItem(KEY),
};

export class ApiError extends Error {
  constructor(readonly status: number, message: string) {
    super(message);
  }
}

let onExpired = () => {};
export const onSessionExpired = (handler: () => void) => {
  onExpired = handler;
};

/** The bytes of a protected file. They are only ever shown as text or saved, never rendered as a page. */
export async function apiBytes(path: string): Promise<ArrayBuffer> {
  const response = await fetch(path, { headers: { Authorization: `Bearer ${token.get() ?? ""}` } }).catch(() => null);
  if (!response?.ok) throw new ApiError(response?.status ?? 0, response ? `The file is not available (${response.status}).` : "PILOT did not answer.");
  return response.arrayBuffer();
}

export async function api<T>(path: string, init: { method?: string; body?: unknown } = {}): Promise<T> {
  const headers: Record<string, string> = {};
  const held = token.get();
  if (held) headers.Authorization = `Bearer ${held}`;
  if (init.body !== undefined) headers["Content-Type"] = "application/json";
  let response: Response;
  try {
    response = await fetch(path, { method: init.method ?? "GET", headers, body: init.body === undefined ? undefined : JSON.stringify(init.body) });
  } catch {
    throw new ApiError(0, "PILOT did not answer. Check that the local stack is running.");
  }
  const data: unknown = await response.json().catch(() => null);
  if (!response.ok) {
    if (response.status === 401 && held) {
      token.clear();
      onExpired();
    }
    const detail = (data as { detail?: unknown } | null)?.detail;
    throw new ApiError(response.status, typeof detail === "string" ? detail : `The request was refused (${response.status}).`);
  }
  return data as T;
}
