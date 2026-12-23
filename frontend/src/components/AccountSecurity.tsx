import { useEffect, useState, type FormEvent } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import {
  changePassword, confirmMfaSetup, endMyOtherSessions, endMySession, get, mfaStatus, mySessions, newBackupCodes, post,
  setPasswordPrompt, startMfaSetup, type MfaStatus, type MySession,
} from "../api";
import { formatHospitalDateTime } from "../dates";
import { Modal } from "./Modal";
import { Banner } from "./ui";

const MIN_PASSWORD = 15;

/** Asks for the password again when the server refuses a high-risk Admin action without a recent one (api.ts). The
 * server checks it and remembers it for five minutes on this session only; nothing is kept in the browser. */
export function ReauthPrompt() {
  const [pending, setPending] = useState<((password: string | null) => void) | null>(null);
  const [password, setPassword] = useState("");
  useEffect(() => {
    setPasswordPrompt(() => new Promise<string | null>((resolve) => setPending(() => resolve)));
    return () => setPasswordPrompt(null);
  }, []);
  if (!pending) return null;
  const finish = (value: string | null) => { pending(value); setPending(null); setPassword(""); };
  const submit = (event: FormEvent) => { event.preventDefault(); finish(password); };
  return (
    <Modal title="Confirm your password" onClose={() => finish(null)} width={420}>
      <form onSubmit={submit} style={{ display: "grid", gap: 12 }}>
        <p style={{ margin: 0 }}>This action needs your password again. It stays confirmed for five minutes on this computer.</p>
        <input className="input" type="password" aria-label="Password" value={password} onChange={(e) => setPassword(e.target.value)}
          autoComplete="current-password" required />
        <div style={{ display: "flex", gap: 8, justifyContent: "flex-end" }}>
          <button type="button" className="btn" onClick={() => finish(null)}>Cancel</button>
          <button type="submit" className="btn btn-primary">Confirm</button>
        </div>
      </form>
    </Modal>
  );
}

function BackupCodes({ codes }: { codes: string[] }) {
  return (
    <div role="status">
      <p style={{ margin: "0 0 6px" }}><b>Backup codes</b>: each works once. Save them now; they are not shown again.</p>
      <ol style={{ columns: 2, fontFamily: "monospace", margin: 0 }}>{codes.map((c) => <li key={c}>{c}</li>)}</ol>
    </div>
  );
}

/** One's own sign-in: change password; set up, replace or renew the authenticator and backup codes. */
export function AccountDialog({ onClose }: { onClose: () => void }) {
  const status = useQuery<MfaStatus>({ queryKey: ["mfa-status"], queryFn: mfaStatus });
  const queryClient = useQueryClient();
  const [current, setCurrent] = useState("");
  const [next, setNext] = useState("");
  const [setup, setSetup] = useState<{ secret: string; uri: string } | null>(null);
  const [code, setCode] = useState("");
  const [currentCode, setCurrentCode] = useState(""); // from the authenticator already set up, to replace or renew it
  const [codes, setCodes] = useState<string[] | null>(null);
  const [message, setMessage] = useState<{ ok: boolean; text: string } | null>(null);
  const [busy, setBusy] = useState(false);

  const run = async (work: () => Promise<void>) => {
    setBusy(true);
    setMessage(null);
    try { await work(); } catch (err: any) { setMessage({ ok: false, text: err?.message || "That did not work" }); } finally { setBusy(false); }
  };
  const submitPassword = (event: FormEvent) => {
    event.preventDefault();
    void run(async () => {
      await changePassword(current, next);
      setCurrent(""); setNext("");
      setMessage({ ok: true, text: "Password changed. Your other sessions were signed out." });
    });
  };
  const submitCode = (event: FormEvent) => {
    event.preventDefault();
    void run(async () => {
      const result = await confirmMfaSetup(code);
      setSetup(null); setCode(""); setCodes(result.backup_codes);
      await queryClient.invalidateQueries({ queryKey: ["mfa-status"] });
    });
  };
  const mfa = status.data;

  return (
    <Modal title="Your sign-in" onClose={onClose} width={520}>
      <div style={{ display: "grid", gap: 18 }}>
        <form onSubmit={submitPassword} style={{ display: "grid", gap: 10 }}>
          <h3 style={{ margin: 0 }}>Change password</h3>
          <input className="input" type="password" aria-label="Current password" placeholder="Current password" value={current}
            onChange={(e) => setCurrent(e.target.value)} autoComplete="current-password" required />
          <input className="input" type="password" aria-label="New password" placeholder={`New password (at least ${MIN_PASSWORD} characters)`}
            value={next} onChange={(e) => setNext(e.target.value)} autoComplete="new-password" minLength={MIN_PASSWORD} required />
          <button type="submit" className="btn btn-primary" disabled={busy}>Change password</button>
        </form>

        <section style={{ display: "grid", gap: 10 }}>
          <h3 style={{ margin: 0 }}>Two-step sign-in</h3>
          {!mfa ? <p style={{ margin: 0 }}>Loading…</p> : mfa.mode === "off" ? (
            <p style={{ margin: 0 }}>Not switched on for this hospital.</p>
          ) : (
            <>
              <p style={{ margin: 0 }}>
                {mfa.enrolled ? `On. ${mfa.backup_codes_left} backup code(s) left.` : mfa.required ? "Required for your role, not set up yet." : "Not set up."}
              </p>
              {setup ? (
                <form onSubmit={submitCode} style={{ display: "grid", gap: 8 }}>
                  <span>Add this setup key to your authenticator app, or <a href={setup.uri}>open it on your phone</a>:</span>
                  <code style={{ wordBreak: "break-all", userSelect: "all" }}>{setup.secret.replace(/(.{4})/g, "$1 ").trim()}</code>
                  <input className="input" aria-label="Code shown by the app" placeholder="Code shown by the app" value={code}
                    onChange={(e) => setCode(e.target.value)} autoComplete="one-time-code" required />
                  <button type="submit" className="btn btn-primary" disabled={busy}>Turn on</button>
                </form>
              ) : (
                <div style={{ display: "flex", gap: 8, flexWrap: "wrap" }}>
                  {mfa.enrolled ? (
                    <input className="input" aria-label="Current code from your authenticator app, or a backup code"
                      placeholder="Current code or backup code" value={currentCode} onChange={(e) => setCurrentCode(e.target.value)}
                      autoComplete="one-time-code" style={{ flexBasis: "100%" }} />
                  ) : null}
                  <button type="button" className="btn" disabled={busy || (mfa.enrolled && !currentCode.trim())}
                    onClick={() => void run(async () => { setSetup(await startMfaSetup(mfa.enrolled ? currentCode : undefined)); setCurrentCode(""); })}>
                    {mfa.enrolled ? "Move to a new phone" : "Set up authenticator app"}
                  </button>
                  {mfa.enrolled ? (
                    <button type="button" className="btn" disabled={busy || !currentCode.trim()}
                      onClick={() => void run(async () => { setCodes((await newBackupCodes(currentCode)).backup_codes); setCurrentCode(""); await queryClient.invalidateQueries({ queryKey: ["mfa-status"] }); })}>
                      New backup codes
                    </button>
                  ) : null}
                </div>
              )}
              {codes ? <BackupCodes codes={codes} /> : null}
            </>
          )}
        </section>
        {message ? <Banner tone={message.ok ? "success" : "danger"} role={message.ok ? "status" : "alert"}>{message.text}</Banner> : null}

        <YourSessions />
      </div>
    </Modal>
  );
}

const METHOD_LABELS: Record<string, string> = {
  password: "Password",
  password_totp: "Password + authenticator app",
  password_backup_code: "Password + backup code",
  local_demo: "Local demo sign-in",
};

const when = (value: string) => formatHospitalDateTime(value, "en-GB", { day: "2-digit", month: "short", hour: "2-digit", minute: "2-digit" });

/** One's own open sessions, this browser first, with sign out for the others. Signing out another session asks for
 * the password again (server rule); this browser's own session is ended with the normal sign out. */
function YourSessions() {
  const queryClient = useQueryClient();
  const list = useQuery({ queryKey: ["my-sessions"], queryFn: mySessions });
  const [message, setMessage] = useState<{ ok: boolean; text: string } | null>(null);
  const [busy, setBusy] = useState(false);
  const sessions: MySession[] = list.data?.sessions ?? [];
  const others = sessions.filter((s) => !s.current).length;

  const act = async (work: () => Promise<string>) => {
    setBusy(true);
    setMessage(null);
    try { setMessage({ ok: true, text: await work() }); } catch (err: any) { setMessage({ ok: false, text: err?.message || "That did not work" }); }
    finally { setBusy(false); await queryClient.invalidateQueries({ queryKey: ["my-sessions"] }); }
  };

  return (
    <section style={{ display: "grid", gap: 10 }}>
      <h3 style={{ margin: 0 }}>Your sessions</h3>
      {list.isLoading ? <p style={{ margin: 0 }}>Loading…</p> : list.isError ? (
        <Banner tone="danger" role="alert">Your sessions could not be loaded.</Banner>
      ) : (
        <ul style={{ listStyle: "none", padding: 0, margin: 0, display: "grid", gap: 8 }}>
          {sessions.map((s) => (
            <li key={s.handle} style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 8 }}>
              <span>
                <b>{s.current ? "This browser" : "Another session"}</b>
                {" · "}{(s.method && METHOD_LABELS[s.method]) || "Signed in before this list existed"}
                <br />
                <span className="muted">Signed in {when(s.signed_in_at)} · last active {when(s.last_active_at)} · ends by {when(s.ends_by)}</span>
              </span>
              {s.current ? null : (
                <button type="button" className="btn btn-sm" disabled={busy}
                  onClick={() => void act(async () => { await endMySession(s.handle); return "That session was signed out."; })}>
                  Sign out
                </button>
              )}
            </li>
          ))}
        </ul>
      )}
      {others > 0 ? (
        <button type="button" className="btn" disabled={busy}
          onClick={() => void act(async () => { const { ended } = await endMyOtherSessions(); return `${ended} other session(s) signed out. This browser stays signed in.`; })}>
          Sign out all other sessions
        </button>
      ) : list.isSuccess ? <p className="muted" style={{ margin: 0 }}>No other sessions.</p> : null}
      {message ? <Banner tone={message.ok ? "success" : "danger"} role={message.ok ? "status" : "alert"}>{message.text}</Banner> : null}
    </section>
  );
}

type AccountRow = { id: string; name: string; role: string; has_password: boolean; mfa_enrolled: boolean; mfa_required: boolean; is_self: boolean };

/** Admin: help someone who cannot sign in. A one-time reset code to hand over in person, or reset a lost
 * authenticator (which signs that person out everywhere). Each asks for the Admin's password again. */
export function AdminAccounts() {
  const list = useQuery<{ accounts: AccountRow[]; mfa_mode: string }>({ queryKey: ["accounts"], queryFn: () => get("/accounts") });
  const queryClient = useQueryClient();
  const [issued, setIssued] = useState<{ name: string; code: string; expires_at: string } | null>(null);
  const [message, setMessage] = useState<{ ok: boolean; text: string } | null>(null);

  const issue = async (row: AccountRow) => {
    setMessage(null);
    try {
      const result = await post<{ code: string; expires_at: string }>(`/accounts/${encodeURIComponent(row.id)}/reset-code`);
      setIssued({ name: row.name, ...result });
    } catch (err: any) { setMessage({ ok: false, text: err?.message || "No code was issued" }); }
  };
  const resetMfa = async (row: AccountRow) => {
    if (!window.confirm(`Reset ${row.name}'s authenticator? They are signed out everywhere and set it up again.`)) return;
    setMessage(null);
    try {
      await post(`/accounts/${encodeURIComponent(row.id)}/mfa-reset`);
      setMessage({ ok: true, text: `${row.name}'s authenticator was reset and their sessions ended.` });
      await queryClient.invalidateQueries({ queryKey: ["accounts"] });
    } catch (err: any) { setMessage({ ok: false, text: err?.message || "Nothing was reset" }); }
  };

  return (
    <section className="his-box ins-section" aria-labelledby="sign-in-help">
      <h2 id="sign-in-help" className="his-box-title">Sign-in help</h2>
      <p className="muted" style={{ marginTop: 0 }}>For someone who forgot their password or lost their phone. Hand a reset code over in person only.</p>
      {issued ? (
        <Banner tone="success" role="status" actions={<button type="button" className="btn btn-sm" onClick={() => setIssued(null)}>Done, hide it</button>}>
          Reset code for <b>{issued.name}</b> (shown once, valid until {issued.expires_at.replace("T", " ")}):
          <code style={{ display: "block", wordBreak: "break-all", userSelect: "all", marginTop: 6 }}>{issued.code}</code>
        </Banner>
      ) : null}
      {message ? <Banner tone={message.ok ? "success" : "danger"} role={message.ok ? "status" : "alert"}>{message.text}</Banner> : null}
      <table className="table">
        <thead><tr><th>Name</th><th>Role</th><th>Two-step sign-in</th><th /></tr></thead>
        <tbody>
          {(list.data?.accounts ?? []).map((row) => (
            <tr key={row.id}>
              <td>{row.name}</td>
              <td>{row.role}</td>
              <td>{row.mfa_enrolled ? "On" : row.mfa_required ? "Required, not set up" : "Off"}</td>
              <td style={{ textAlign: "right", whiteSpace: "nowrap" }}>
                {row.is_self ? <span className="muted">You</span> : (<>
                  <button type="button" className="btn btn-sm" onClick={() => void issue(row)}>Reset code</button>{" "}
                  {row.mfa_enrolled ? <button type="button" className="btn btn-sm" onClick={() => void resetMfa(row)}>Reset authenticator</button> : null}
                </>)}
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </section>
  );
}
