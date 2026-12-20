import type { DemoAccount, Draft, EmailDetail, EmailListItem, Me, Stats, View } from "./types";

export class ApiError extends Error {
  constructor(
    public status: number,
    message: string,
  ) {
    super(message);
  }
}

async function request<T>(key: string | null, path: string, init: RequestInit = {}): Promise<T> {
  const headers: Record<string, string> = { "Content-Type": "application/json" };
  if (key) headers.Authorization = `Bearer ${key}`;
  const res = await fetch(path, { ...init, headers: { ...headers, ...(init.headers ?? {}) } });
  if (!res.ok) {
    let message = res.statusText;
    try {
      const body = await res.json();
      message = typeof body.detail === "string" ? body.detail : JSON.stringify(body.detail);
    } catch {
      /* not JSON */
    }
    throw new ApiError(res.status, message);
  }
  return (await res.json()) as T;
}

export function createApi(key: string) {
  return {
    me: () => request<Me>(key, "/api/me"),
    stats: () => request<Stats>(key, "/api/stats"),
    emails: (view: View) => request<EmailListItem[]>(key, `/api/emails?view=${view}`),
    email: (id: string) => request<EmailDetail>(key, `/api/emails/${id}`),
    editDraft: (id: string, body: string) =>
      request<Draft>(key, `/api/drafts/${id}`, { method: "PATCH", body: JSON.stringify({ body }) }),
    approve: (id: string, body?: string) =>
      request<Draft>(key, `/api/drafts/${id}/approve`, {
        method: "POST",
        body: JSON.stringify(body === undefined ? {} : { body }),
      }),
    reject: (id: string, reason: string) =>
      request<Draft>(key, `/api/drafts/${id}/reject`, {
        method: "POST",
        body: JSON.stringify({ reason }),
      }),
    simulateInbound: (email: { from_address: string; from_name: string; subject: string; body: string }) =>
      request<{ email_id: string }>(key, "/api/demo/inbound", {
        method: "POST",
        body: JSON.stringify(email),
      }),
  };
}

export type Api = ReturnType<typeof createApi>;

export const demoAccounts = () => request<DemoAccount[]>(null, "/api/demo/accounts");
