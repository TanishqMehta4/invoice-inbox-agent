// Mirrors backend/app/schemas.py

export type Urgency = "low" | "medium" | "high";
export type DraftStatus = "pending" | "sending" | "sent" | "send_failed" | "rejected";
export type View = "needs_review" | "sent" | "rejected" | "all";

export interface Me {
  user_id: string;
  email: string;
  display_name: string;
  tenant_id: string;
  tenant_name: string;
  demo_mode: boolean;
}

export interface DemoAccount {
  tenant: string;
  user: string;
  api_key: string;
}

export interface EmailListItem {
  id: string;
  from_address: string;
  from_name: string;
  subject: string;
  received_at: string;
  status: "received" | "triaged" | "failed";
  category: string | null;
  urgency: Urgency | null;
  risk_level: Urgency | null;
  summary: string | null;
  draft_status: DraftStatus | null;
}

export interface Triage {
  category: string;
  urgency: Urgency;
  summary: string;
  requested_action: string;
  invoice_numbers: string[];
  sender_verified: boolean;
  vendor_name: string | null;
  risk_level: Urgency;
  risk_flags: string[];
  risk_details: Record<string, string>;
  model: string;
  prompt_version: string;
  latency_ms: number;
}

export interface Invoice {
  id: string;
  invoice_number: string;
  vendor_name: string;
  po_number: string | null;
  amount: string;
  currency: string;
  status: string;
  invoice_date: string;
  due_date: string;
  scheduled_payment_date: string | null;
  paid_at: string | null;
  payment_reference: string | null;
}

export interface Draft {
  id: string;
  status: DraftStatus;
  body: string;
  original_body: string;
  source: "llm" | "template";
  template: string | null;
  flags: string[];
  reviewed_by_email: string | null;
  reviewed_at: string | null;
  reject_reason: string | null;
  sent_at: string | null;
  last_error: string | null;
  created_at: string;
}

export interface AuditEntry {
  actor: string;
  action: string;
  details: Record<string, unknown>;
  created_at: string;
}

export interface EmailDetail {
  id: string;
  from_address: string;
  from_name: string;
  subject: string;
  body_text: string;
  received_at: string;
  status: string;
  triage: Triage | null;
  invoices: Invoice[];
  draft: Draft | null;
  history: AuditEntry[];
}

export interface Stats {
  pending_review: number;
  high_risk_pending: number;
  sent_today: number;
  total_emails: number;
}
