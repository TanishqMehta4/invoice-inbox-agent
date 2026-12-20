import { relativeTime } from "../format";
import type { EmailListItem, View } from "../types";
import { CategoryBadge, DraftStatusBadge, RiskBadge, UrgencyBadge } from "./Badges";

const VIEWS: { id: View; label: string }[] = [
  { id: "needs_review", label: "Needs review" },
  { id: "sent", label: "Sent" },
  { id: "rejected", label: "Rejected" },
  { id: "all", label: "All" },
];

interface Props {
  emails: EmailListItem[];
  view: View;
  onView: (v: View) => void;
  selected: string | null;
  onSelect: (id: string) => void;
}

export function Inbox({ emails, view, onView, selected, onSelect }: Props) {
  return (
    <section className="inbox" aria-label="Inbox">
      <nav className="tabs" role="tablist">
        {VIEWS.map((v) => (
          <button
            key={v.id}
            role="tab"
            aria-selected={view === v.id}
            className={`tab ${view === v.id ? "tab-active" : ""}`}
            onClick={() => onView(v.id)}
          >
            {v.label}
          </button>
        ))}
      </nav>
      {emails.length === 0 ? (
        <p className="muted inbox-empty">
          {view === "needs_review" ? "All caught up. Nothing is waiting for review." : "No emails here yet."}
        </p>
      ) : (
        <ul className="email-list">
          {emails.map((e) => (
            <li key={e.id}>
              <button
                className={`email-row ${selected === e.id ? "email-row-selected" : ""} ${
                  e.risk_level === "high" ? "email-row-risk" : ""
                }`}
                onClick={() => onSelect(e.id)}
              >
                <div className="email-row-top">
                  <span className="email-from">{e.from_name || e.from_address}</span>
                  <span className="muted small">{relativeTime(e.received_at)}</span>
                </div>
                <div className="email-subject">{e.subject || "(no subject)"}</div>
                {e.summary && <div className="email-summary muted">{e.summary}</div>}
                <div className="badges">
                  <RiskBadge level={e.risk_level} />
                  <UrgencyBadge urgency={e.urgency} />
                  <CategoryBadge category={e.category} />
                  <DraftStatusBadge status={e.status === "failed" ? "triage_failed" : e.draft_status} />
                </div>
              </button>
            </li>
          ))}
        </ul>
      )}
    </section>
  );
}
