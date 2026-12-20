import { useState } from "react";

import type { Api } from "../api";

const EXAMPLES = [
  {
    label: "Status question",
    from_address: "billing@lonestarfreight.example",
    from_name: "Dana Whitfield",
    subject: "Has INV-0998 been paid?",
    body: "Hi, can you confirm whether INV-0998 has been paid? Thanks, Dana",
  },
  {
    label: "Bank change (phishing)",
    from_address: "accounts@summ1toffice.example",
    from_name: "Priya Shah",
    subject: "New bank account for payments",
    body: "Hello, we have a new bank account. Please update your records and send future payments to the account below. Routing number 000999888.",
  },
  {
    label: "Short payment",
    from_address: "payroll@brightlinestaffing.example",
    from_name: "Marcus Lee",
    subject: "Invoice BLS-2231 short paid?",
    body: "We think invoice BLS-2231 was short paid by $400. Can you check?",
  },
];

export function SimulateDialog({
  api,
  onClose,
  onSent,
}: {
  api: Api;
  onClose: () => void;
  onSent: (emailId: string) => void;
}) {
  const [form, setForm] = useState({ ...EXAMPLES[0] });
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const field = (name: keyof typeof form) => ({
    value: form[name],
    onChange: (e: { target: { value: string } }) => setForm({ ...form, [name]: e.target.value }),
  });

  return (
    <div className="modal-backdrop" role="dialog" aria-modal="true" aria-labelledby="sim-title">
      <div className="modal">
        <h2 id="sim-title">Simulate an incoming email</h2>
        <p className="muted small">
          It lands in this company's demo inbox, the worker triages it, and a draft appears for review.
        </p>
        <div className="row examples">
          {EXAMPLES.map((ex) => (
            <button key={ex.label} className="chip" onClick={() => setForm({ ...ex })}>
              {ex.label}
            </button>
          ))}
        </div>
        <form
          onSubmit={async (e) => {
            e.preventDefault();
            setBusy(true);
            setError(null);
            try {
              const { email_id } = await api.simulateInbound({
                from_address: form.from_address,
                from_name: form.from_name,
                subject: form.subject,
                body: form.body,
              });
              onSent(email_id);
            } catch (err) {
              setError(String(err));
            } finally {
              setBusy(false);
            }
          }}
        >
          <label htmlFor="sim-from">From address</label>
          <input id="sim-from" {...field("from_address")} required />
          <label htmlFor="sim-name">From name</label>
          <input id="sim-name" {...field("from_name")} />
          <label htmlFor="sim-subject">Subject</label>
          <input id="sim-subject" {...field("subject")} />
          <label htmlFor="sim-body">Body</label>
          <textarea id="sim-body" rows={6} {...field("body")} required />
          {error && <p className="error">{error}</p>}
          <div className="row">
            <button className="btn btn-primary" type="submit" disabled={busy}>
              {busy ? "Sending…" : "Deliver to inbox"}
            </button>
            <button className="btn btn-quiet" type="button" onClick={onClose}>
              Cancel
            </button>
          </div>
        </form>
      </div>
    </div>
  );
}
