export const CATEGORY_LABELS: Record<string, string> = {
  payment_status: "Payment status",
  invoice_submission: "Invoice submitted",
  remittance_request: "Remittance request",
  dispute: "Dispute",
  bank_details_change: "Bank details change",
  other: "Other",
};

export const FLAG_LABELS: Record<string, string> = {
  bank_change_request: "Bank change request",
  lookalike_domain: "Look-alike domain",
  unverified_sender: "Unverified sender",
  invoice_not_found: "Invoice not found",
  amount_mismatch: "Amount mismatch",
  llm_failed: "Model failed",
  draft_grounding_failed: "Draft not grounded",
};

export const DRAFT_STATUS_LABELS: Record<string, string> = {
  pending: "Needs review",
  sending: "Sending…",
  sent: "Sent",
  send_failed: "Send failed",
  rejected: "Rejected",
  triage_failed: "Triage failed",
};

export const ACTION_LABELS: Record<string, string> = {
  email_received: "Email received",
  email_triaged: "Triaged",
  draft_created: "Draft written",
  draft_edited: "Draft edited",
  draft_approved: "Approved",
  reply_sent: "Reply sent",
  send_failed: "Send failed",
  draft_rejected: "Rejected",
  triage_failed: "Triage failed",
};

export function label(map: Record<string, string>, key: string | null | undefined): string {
  if (!key) return "";
  return map[key] ?? key.replace(/_/g, " ");
}

export function formatMoney(amount: string | number, currency = "USD"): string {
  const value = typeof amount === "string" ? Number(amount) : amount;
  return new Intl.NumberFormat("en-US", { style: "currency", currency }).format(value);
}

export function formatDate(iso: string | null): string {
  if (!iso) return "—";
  // Dates without a time are calendar dates: don't let the browser shift them by timezone.
  const d = /^\d{4}-\d{2}-\d{2}$/.test(iso) ? new Date(`${iso}T12:00:00`) : new Date(iso);
  return d.toLocaleDateString("en-US", { month: "short", day: "numeric", year: "numeric" });
}

export function relativeTime(iso: string, now: Date = new Date()): string {
  const minutes = Math.round((now.getTime() - new Date(iso).getTime()) / 60000);
  if (minutes < 1) return "just now";
  if (minutes < 60) return `${minutes}m ago`;
  const hours = Math.round(minutes / 60);
  if (hours < 24) return `${hours}h ago`;
  return `${Math.round(hours / 24)}d ago`;
}

export function senderLabel(name: string, address: string): string {
  return name ? `${name} <${address}>` : address;
}
