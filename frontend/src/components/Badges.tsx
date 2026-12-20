import { CATEGORY_LABELS, DRAFT_STATUS_LABELS, FLAG_LABELS, label } from "../format";
import type { Urgency } from "../types";

export function UrgencyBadge({ urgency }: { urgency: Urgency | null }) {
  if (!urgency) return null;
  return <span className={`badge urgency-${urgency}`}>{urgency}</span>;
}

export function CategoryBadge({ category }: { category: string | null }) {
  if (!category) return null;
  return <span className="badge badge-category">{label(CATEGORY_LABELS, category)}</span>;
}

export function RiskBadge({ level }: { level: Urgency | null }) {
  if (!level || level === "low") return null;
  return <span className={`badge risk-${level}`}>{level === "high" ? "High risk" : "Caution"}</span>;
}

export function DraftStatusBadge({ status }: { status: string | null }) {
  if (!status) return <span className="badge badge-muted">Triaging…</span>;
  return <span className={`badge draft-${status}`}>{label(DRAFT_STATUS_LABELS, status)}</span>;
}

export function FlagBadge({ flag }: { flag: string }) {
  return <span className="badge badge-flag">{label(FLAG_LABELS, flag)}</span>;
}
