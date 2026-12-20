import { useState } from "react";

import type { Api } from "../api";
import { FLAG_LABELS, label } from "../format";
import type { Draft } from "../types";
import { DraftStatusBadge } from "./Badges";

interface Props {
  api: Api;
  draft: Draft;
  to: string;
  highRisk: boolean;
  onChanged: () => void;
}

export function DraftPanel({ api, draft, to, highRisk, onChanged }: Props) {
  const [body, setBody] = useState(draft.body);
  const [confirming, setConfirming] = useState(false);
  const [rejecting, setRejecting] = useState(false);
  const [reason, setReason] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const dirty = body !== draft.body;
  const editable = draft.status === "pending";

  async function run(action: () => Promise<unknown>) {
    setBusy(true);
    setError(null);
    try {
      await action();
      onChanged();
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
      onChanged();
    } finally {
      setBusy(false);
      setConfirming(false);
    }
  }

  const source =
    draft.source === "llm"
      ? "Written by the model from our records"
      : `Template: ${label({}, draft.template)}`;

  return (
    <div className="card draft-card">
      <div className="card-title draft-title">
        Reply to {to}
        <DraftStatusBadge status={draft.status} />
      </div>
      <div className="muted small">{source}</div>
      {draft.flags.length > 0 && (
        <div className="small warn">{draft.flags.map((f) => label(FLAG_LABELS, f)).join(" · ")}</div>
      )}

      {editable ? (
        <>
          <textarea
            aria-label="Reply text"
            className="draft-text"
            value={body}
            onChange={(e) => setBody(e.target.value)}
            rows={14}
            disabled={busy}
          />
          <div className="row small muted">
            {dirty ? "Edited" : "Unedited agent draft"}
            {body !== draft.original_body && (
              <button className="link" onClick={() => setBody(draft.original_body)} disabled={busy}>
                Restore agent's draft
              </button>
            )}
            {dirty && (
              <button
                className="link"
                onClick={() => run(() => api.editDraft(draft.id, body))}
                disabled={busy}
              >
                Save without sending
              </button>
            )}
          </div>
        </>
      ) : (
        <pre className="draft-text draft-final">{draft.body}</pre>
      )}

      {draft.status === "send_failed" && (
        <div className="banner banner-error small">
          Sending failed: {draft.last_error}. Retrying sends this exact reply again.
        </div>
      )}
      {draft.status === "sending" && (
        <div className="banner small">
          Sending… If this doesn't change, check the mailbox's Sent Items before doing anything.
        </div>
      )}
      {draft.status === "sent" && (
        <p className="small muted">
          Approved by {draft.reviewed_by_email} · sent{" "}
          {draft.sent_at && new Date(draft.sent_at).toLocaleString()}
        </p>
      )}
      {draft.status === "rejected" && (
        <p className="small muted">
          Rejected by {draft.reviewed_by_email}
          {draft.reject_reason ? `: “${draft.reject_reason}”` : ""}
        </p>
      )}

      {(draft.status === "pending" || draft.status === "send_failed") && !rejecting && (
        <div className="actions">
          {confirming ? (
            <div className="confirm">
              <p>
                Send this reply to <strong>{to}</strong>?{highRisk && " This email is flagged high risk."}
              </p>
              <div className="row">
                <button
                  className="btn btn-primary"
                  disabled={busy}
                  onClick={() => run(() => api.approve(draft.id, dirty ? body : undefined))}
                >
                  {busy ? "Sending…" : "Yes, send it"}
                </button>
                <button className="btn btn-quiet" disabled={busy} onClick={() => setConfirming(false)}>
                  Cancel
                </button>
              </div>
            </div>
          ) : (
            <>
              <button
                className="btn btn-primary"
                disabled={busy || !body.trim()}
                onClick={() => setConfirming(true)}
              >
                {draft.status === "send_failed"
                  ? "Retry send"
                  : dirty
                    ? "Approve edited reply"
                    : "Approve & send"}
              </button>
              <button className="btn" disabled={busy} onClick={() => setRejecting(true)}>
                Reject
              </button>
            </>
          )}
        </div>
      )}

      {rejecting && (
        <form
          className="reject"
          onSubmit={(e) => {
            e.preventDefault();
            void run(() => api.reject(draft.id, reason)).then(() => setRejecting(false));
          }}
        >
          <label htmlFor="reason">Why reject it? (optional, helps improve the agent)</label>
          <input id="reason" value={reason} onChange={(e) => setReason(e.target.value)} />
          <div className="row">
            <button className="btn btn-danger" type="submit" disabled={busy}>
              Reject draft
            </button>
            <button className="btn btn-quiet" type="button" onClick={() => setRejecting(false)}>
              Cancel
            </button>
          </div>
        </form>
      )}

      {error && <p className="error">{error}</p>}
    </div>
  );
}
