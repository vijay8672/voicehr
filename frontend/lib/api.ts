/** REST client. Calls go to /api/* on this origin, and Next.js proxies them to the backend. */

export type Slot = "emp" | "mgr" | undefined;

export interface UserInfo {
  name: string;
  first_name: string;
  role: "employee" | "manager" | string;
  is_manager: boolean;
  preferred_language?: string | null;
  tenant: string;
}

export interface PublicConfig {
  mock_hrms: boolean;
  model: string;
  region: string;
  voice_enabled: boolean;
  grounding: string;
  prompt_version: string;
  ws_url: string | null;
  privacy?: PrivacyInfo;
}

export interface PrivacyInfo {
  notice_version: string;
  contact: string | null;
  controller: string | null;
  region: string;
  audit_retention_days: number;
  inventory: { data: string; use: string; kept: string }[];
}

export interface MockUser {
  username: string;
  name: string;
  role: string;
  language: string;
}

export interface LeaveItem {
  id: string;
  employee_name?: string;
  leave_type_name?: string;
  start_date: string;
  end_date: string;
  days?: number;
  status: string;
  reason?: string | null;
  rejection_reason?: string | null;
}

export interface BalanceItem {
  leave_type_name: string;
  code?: string;
  available: number;
  used: number;
  pending: number;
  total?: number;
  eligible: boolean;
}

export class ApiError extends Error {
  constructor(public status: number, message: string) {
    super(message);
  }
}

async function call<T>(path: string, init: RequestInit = {}, slot?: Slot): Promise<T> {
  const headers = new Headers(init.headers);
  if (init.body) headers.set("Content-Type", "application/json");
  if (slot) headers.set("X-VHR-Slot", slot);
  const res = await fetch(path, { ...init, headers, credentials: "same-origin", cache: "no-store" });
  if (!res.ok) {
    let msg = res.statusText;
    try {
      const j = await res.json();
      msg = typeof j.detail === "string" ? j.detail : msg;
    } catch {
      /* not json */
    }
    throw new ApiError(res.status, msg);
  }
  return (await res.json()) as T;
}

export const api = {
  config: () => call<PublicConfig>("/api/config"),
  mockUsers: () => call<MockUser[]>("/api/auth/mock-users"),
  login: (username: string, password: string, slot?: Slot) =>
    call<UserInfo>("/api/auth/login", { method: "POST", body: JSON.stringify({ username, password }) }, slot),
  mockLogin: (username: string, slot?: Slot) =>
    call<UserInfo>("/api/auth/mock-login", { method: "POST", body: JSON.stringify({ username }) }, slot),
  logout: (slot?: Slot) => call<{ status: string }>("/api/auth/logout", { method: "POST" }, slot),
  me: (slot?: Slot) => call<UserInfo>("/api/auth/me", {}, slot),
  ticket: (slot?: Slot) => call<{ ticket: string; path: string }>("/api/voice/ticket", { method: "POST" }, slot),
  approvals: (slot?: Slot) => call<{ items: LeaveItem[] }>("/api/approvals", {}, slot),
  myRequests: (slot?: Slot) => call<{ items: LeaveItem[] }>("/api/my/requests", {}, slot),
  balances: (slot?: Slot) => call<{ items: BalanceItem[] }>("/api/my/balances", {}, slot),
  metrics: (slot?: Slot) => call<MetricsSummary>("/api/metrics/summary", {}, slot),
  myData: (slot?: Slot) => call<Record<string, unknown>>("/api/privacy/my-data", {}, slot),
  demoReset: (slot?: Slot) => call<{ status: string }>("/api/demo/reset", { method: "POST" }, slot),
  eraseDetails: (slot?: Slot) =>
    call<{ status: string; records_cleared: number }>("/api/privacy/erase-details", { method: "POST" }, slot),
};

let configPromise: Promise<PublicConfig> | null = null;
/** The public config, fetched once per page load. */
export function getConfig(): Promise<PublicConfig> {
  configPromise ??= api.config().catch((e) => {
    configPromise = null;
    throw e;
  });
  return configPromise;
}

/** Cloud region code to the city people know. */
export function regionName(code: string): string {
  return ({ "asia-south1": "Mumbai", "asia-south2": "Delhi" } as Record<string, string>)[code] ?? code;
}

export interface MetricsSummary {
  sessions_total: number;
  sessions_active: number;
  turns: number;
  tool_calls: number;
  successful_writes: number;
  clarifications: number;
  out_of_policy: number;
  escalations: number;
  interruptions: number;
  ttfa_ms_p50: number | null;
  ttfa_ms_p95: number | null;
  client_ttfa_ms_p50?: number | null;
  client_ttfa_ms_p95?: number | null;
  session_seconds_total: number;
  audio_in_s: number;
  audio_out_s: number;
  languages: Record<string, number>;
}

export function fmtDate(iso: string): string {
  const d = new Date(iso + "T00:00:00");
  return d.toLocaleDateString("en-IN", { weekday: "short", day: "numeric", month: "short" });
}

export function fmtRange(a: string, b: string): string {
  return a === b ? fmtDate(a) : `${fmtDate(a)} – ${fmtDate(b)}`;
}
