import { useCallback, useEffect, useMemo, useState } from "react";

import { ApiError, createApi } from "./api";
import { EmailView } from "./components/EmailView";
import { Inbox } from "./components/Inbox";
import { Login } from "./components/Login";
import { SimulateDialog } from "./components/SimulateDialog";
import type { EmailListItem, Me, Stats, View } from "./types";

const KEY_STORAGE = "invoice-inbox.api-key";

function readKey(): string | null {
  try {
    return sessionStorage.getItem(KEY_STORAGE);
  } catch {
    return null;
  }
}

function writeKey(key: string | null) {
  try {
    if (key) sessionStorage.setItem(KEY_STORAGE, key);
    else sessionStorage.removeItem(KEY_STORAGE);
  } catch {
    /* storage unavailable: stay signed in for this page only */
  }
}

export default function App() {
  const [apiKey, setApiKey] = useState<string | null>(readKey);
  const [me, setMe] = useState<Me | null>(null);
  const [loginError, setLoginError] = useState<string | null>(null);

  const signIn = useCallback(async (key: string) => {
    try {
      const who = await createApi(key).me();
      writeKey(key);
      setApiKey(key);
      setMe(who);
      setLoginError(null);
    } catch (e) {
      setLoginError(e instanceof ApiError && e.status === 401 ? "That API key isn't valid." : String(e));
      writeKey(null);
      setApiKey(null);
    }
  }, []);

  const signOut = useCallback(() => {
    writeKey(null);
    setApiKey(null);
    setMe(null);
  }, []);

  useEffect(() => {
    if (apiKey && !me) void signIn(apiKey);
  }, [apiKey, me, signIn]);

  if (!apiKey || !me) return <Login onSignIn={signIn} error={loginError} />;
  // key={tenant}: switching company remounts everything, so no state can carry over.
  return <Workspace key={me.tenant_id} apiKey={apiKey} me={me} onSignOut={signOut} />;
}

function Workspace({ apiKey, me, onSignOut }: { apiKey: string; me: Me; onSignOut: () => void }) {
  const api = useMemo(() => createApi(apiKey), [apiKey]);
  const [view, setView] = useState<View>("needs_review");
  const [emails, setEmails] = useState<EmailListItem[]>([]);
  const [stats, setStats] = useState<Stats | null>(null);
  const [selected, setSelected] = useState<string | null>(null);
  const [refreshTick, setRefreshTick] = useState(0);
  const [simulating, setSimulating] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const refresh = useCallback(() => setRefreshTick((t) => t + 1), []);

  useEffect(() => {
    let cancelled = false;
    Promise.all([api.emails(view), api.stats()])
      .then(([list, s]) => {
        if (cancelled) return;
        setEmails(list);
        setStats(s);
        setError(null);
      })
      .catch((e) => !cancelled && setError(String(e)));
    return () => {
      cancelled = true;
    };
  }, [api, view, refreshTick]);

  // The worker triages in the background; poll so new emails and drafts show up.
  useEffect(() => {
    const id = window.setInterval(refresh, 4000);
    return () => window.clearInterval(id);
  }, [refresh]);

  return (
    <div className="app">
      <header className="topbar">
        <div className="brand">
          <span className="brand-mark" aria-hidden>
            ✉
          </span>
          Invoice Inbox
        </div>
        <div className="tenant">
          <strong>{me.tenant_name}</strong>
          <span className="muted">{me.display_name}</span>
        </div>
        <div className="topbar-actions">
          {me.demo_mode && (
            <button className="btn" onClick={() => setSimulating(true)}>
              Simulate incoming email
            </button>
          )}
          <button className="btn btn-quiet" onClick={onSignOut}>
            Switch account
          </button>
        </div>
      </header>

      {stats && (
        <div className="stats">
          <div className="stat">
            <span className="stat-value">{stats.pending_review}</span> waiting for review
          </div>
          <div className={`stat ${stats.high_risk_pending ? "stat-alert" : ""}`}>
            <span className="stat-value">{stats.high_risk_pending}</span> high risk
          </div>
          <div className="stat">
            <span className="stat-value">{stats.sent_today}</span> sent today
          </div>
          <div className="stat muted">Nothing is sent until a person approves it.</div>
        </div>
      )}
      {error && <div className="banner banner-error">{error}</div>}

      <main className="layout">
        <Inbox
          emails={emails}
          view={view}
          onView={(v) => {
            setView(v);
            setSelected(null);
          }}
          selected={selected}
          onSelect={setSelected}
        />
        {selected ? (
          <EmailView key={selected} api={api} emailId={selected} onChanged={refresh} tick={refreshTick} />
        ) : (
          <section className="detail empty">
            <p>Select an email to review the agent's triage and draft reply.</p>
          </section>
        )}
      </main>

      {simulating && (
        <SimulateDialog
          api={api}
          onClose={() => setSimulating(false)}
          onSent={(id) => {
            setSimulating(false);
            setView("all");
            setSelected(id);
            refresh();
          }}
        />
      )}
    </div>
  );
}
