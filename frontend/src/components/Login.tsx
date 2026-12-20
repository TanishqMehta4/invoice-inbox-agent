import { useEffect, useState } from "react";

import { demoAccounts } from "../api";
import type { DemoAccount } from "../types";

export function Login({ onSignIn, error }: { onSignIn: (key: string) => void; error: string | null }) {
  const [key, setKey] = useState("");
  const [accounts, setAccounts] = useState<DemoAccount[]>([]);

  useEffect(() => {
    demoAccounts()
      .then(setAccounts)
      .catch(() => setAccounts([])); // not in demo mode
  }, []);

  return (
    <div className="login">
      <div className="login-card">
        <h1>Invoice Inbox</h1>
        <p className="muted">
          An AI agent triages your accounts-payable inbox and drafts replies. You approve every send.
        </p>

        {accounts.length > 0 && (
          <>
            <h2>Demo accounts</h2>
            <p className="muted small">Two separate companies. Neither can see the other's data.</p>
            <div className="demo-accounts">
              {accounts.map((a) => (
                <button key={a.api_key} className="demo-account" onClick={() => onSignIn(a.api_key)}>
                  <strong>{a.tenant}</strong>
                  <span>{a.user}</span>
                </button>
              ))}
            </div>
            <div className="divider">or</div>
          </>
        )}

        <form
          onSubmit={(e) => {
            e.preventDefault();
            if (key.trim()) onSignIn(key.trim());
          }}
        >
          <label htmlFor="api-key">API key</label>
          <div className="row">
            <input
              id="api-key"
              type="password"
              autoComplete="off"
              value={key}
              onChange={(e) => setKey(e.target.value)}
              placeholder="iia_…"
            />
            <button className="btn btn-primary" type="submit">
              Sign in
            </button>
          </div>
        </form>
        {error && <p className="error">{error}</p>}
      </div>
    </div>
  );
}
