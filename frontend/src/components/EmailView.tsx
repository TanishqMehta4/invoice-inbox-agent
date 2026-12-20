import { useCallback, useEffect, useState } from "react";

import type { Api } from "../api";
import {
  ACTION_LABELS,
  CATEGORY_LABELS,
  FLAG_LABELS,
  formatDate,
  formatMoney,
  label,
  senderLabel,
} from "../format";
import type { EmailDetail } from "../types";
import { DraftStatusBadge, UrgencyBadge } from "./Badges";
import { DraftPanel } from "./DraftPanel";

interface Props {
  api: Api;
  emailId: string;
  tick: number;
  onChanged: () => void;
}

export function EmailView({ api, emailId, tick, onChanged }: Props) {
  const [email, setEmail] = useState<EmailDetail | null>(null);
  const [error, setError] = useState<string | null>(null);

  const load = useCallback(() => {
    api
      .email(emailId)
      .then((e) => {
        setEmail(e);
        setError(null);
      })
      .catch((e) => setError(String(e)));
  }, [api, emailId]);

  useEffect(load, [load, tick]);

  if (error)
    return (
      <section className="detail">
        <div className="banner banner-error">{error}</div>
      </section>
    );
  if (!email)
    return (
      <section className="detail empty">
        <p>Loading…</p>
      </section>
    );

  const t = email.triage;
  return (
    <section className="detail" aria-label="Email detail">
      <header className="detail-header">
        <h2>{email.subject || "(no subject)"}</h2>
        <div className="detail-meta">
          <span>{senderLabel(email.from_name, email.from_address)}</span>
          {t &&
            (t.sender_verified ? (
              <span className="badge badge-ok">Verified · {t.vendor_name}</span>
            ) : (
              <span className="badge risk-medium">Not a known vendor address</span>
            ))}
          <span className="muted">{new Date(email.received_at).toLocaleString()}</span>
        </div>
      </header>

      {!t && email.status !== "failed" && <div className="banner">The agent is triaging this email…</div>}
      {email.status === "failed" && (
        <div className="banner banner-error">
          Triage failed after several attempts. Handle this one manually.
        </div>
      )}

      {t && t.risk_flags.length > 0 && (
        <div className={`risk-panel risk-panel-${t.risk_level}`} role="alert">
          <strong>
            {t.risk_level === "high" ? "High risk: read before approving" : "Worth a second look"}
          </strong>
          <ul>
            {t.risk_flags.map((f) => (
              <li key={f}>
                <strong>{label(FLAG_LABELS, f)}.</strong> {t.risk_details[f]}
              </li>
            ))}
          </ul>
        </div>
      )}

      <div className="detail-grid">
        <div className="detail-main">
          {t && (
            <div className="card">
              <div className="card-title">Agent's triage</div>
              <dl className="facts">
                <dt>Category</dt>
                <dd>{label(CATEGORY_LABELS, t.category)}</dd>
                <dt>Urgency</dt>
                <dd>
                  <UrgencyBadge urgency={t.urgency} />
                </dd>
                <dt>Summary</dt>
                <dd>{t.summary}</dd>
                <dt>They want</dt>
                <dd>{t.requested_action || "—"}</dd>
                <dt>Invoices</dt>
                <dd>{t.invoice_numbers.length ? t.invoice_numbers.join(", ") : "None mentioned"}</dd>
              </dl>
              <div className="provenance muted small">
                {t.model} · {t.prompt_version} · {t.latency_ms} ms
              </div>
            </div>
          )}

          {email.invoices.length > 0 && (
            <div className="card">
              <div className="card-title">Our records</div>
              <div className="table-wrap">
                <table className="table">
                  <thead>
                    <tr>
                      <th>Invoice</th>
                      <th>Vendor</th>
                      <th className="num">Amount</th>
                      <th>Status</th>
                      <th>Due</th>
                      <th>Payment</th>
                    </tr>
                  </thead>
                  <tbody>
                    {email.invoices.map((i) => (
                      <tr key={i.id}>
                        <td>{i.invoice_number}</td>
                        <td>{i.vendor_name}</td>
                        <td className="num">{formatMoney(i.amount, i.currency)}</td>
                        <td>
                          <span className={`badge inv-${i.status}`}>{i.status}</span>
                        </td>
                        <td>{formatDate(i.due_date)}</td>
                        <td className="small">
                          {i.paid_at
                            ? `Paid ${formatDate(i.paid_at)} · ${i.payment_reference ?? ""}`
                            : i.scheduled_payment_date
                              ? `Scheduled ${formatDate(i.scheduled_payment_date)}`
                              : "—"}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </div>
          )}

          <div className="card">
            <div className="card-title">Original email</div>
            <pre className="email-body">{email.body_text}</pre>
          </div>

          {email.history.length > 0 && (
            <div className="card">
              <div className="card-title">History</div>
              <ol className="timeline">
                {email.history.map((h, i) => (
                  <li key={i}>
                    <span className="timeline-when muted small">
                      {new Date(h.created_at).toLocaleString()}
                    </span>
                    <span>
                      <strong>{label(ACTION_LABELS, h.action)}</strong> by {h.actor}
                    </span>
                  </li>
                ))}
              </ol>
            </div>
          )}
        </div>

        <aside className="detail-side">
          {email.draft ? (
            <DraftPanel
              key={`${email.draft.id}:${email.draft.status}`}
              api={api}
              draft={email.draft}
              to={email.from_address}
              highRisk={t?.risk_level === "high"}
              onChanged={() => {
                load();
                onChanged();
              }}
            />
          ) : (
            <div className="card">
              <div className="card-title">Reply</div>
              <DraftStatusBadge status={null} />
            </div>
          )}
        </aside>
      </div>
    </section>
  );
}
