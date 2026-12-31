import { useEffect, useState, type FormEvent } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import {
  addPasskey, changePassword, confirmMfaSetup, endMyOtherSessions, endMySession, get, mfaStatus, myPasskeys, mySessions,
  newBackupCodes, passkeysSupported, post, removePasskey, removePasskeyWithPasskey, setPasswordPrompt, startMfaSetup, type MfaStatus, type MyPasskey,
  type MySession,
} from "../api";
import { formatHospitalDateTime } from "../dates";
import { Modal } from "./Modal";
import { Banner } from "./ui";

const MIN_PASSWORD = 15;

type SecurityNotice = { id: string; kind: string; text: string; count: number; at: string };

/** One's own sign-in security notices (credential changes, failed attempts on the account): ASVS 6.3.5, 6.3.7. The
 * server sends only the signed-in person's own, and none while USER_NOTICES is off. */
export function SecurityNotices() {
  const queryClient = useQueryClient();
  const notices = useQuery({ queryKey: ["security-notices"], queryFn: () => get<{ notices: SecurityNotice[] }>("/auth/notices") }).data?.notices ?? [];
  const dismiss = async (id: string) => {
    try { await post("/auth/notices/dismiss", { id }); } finally { await queryClient.invalidateQueries({ queryKey: ["security-notices"] }); }
  };
  if (!notices.length) return null;
  return (
    <>
      {notices.map((n) => (
        <Banner key={n.id} tone="warning" role="status" title="Sign-in security"
          actions={<button type="button" className="btn btn-sm" onClick={() => void dismiss(n.id)}>Dismiss</button>}>
          {n.text} <span className="muted">({formatHospitalDateTime(n.at)})</span>
        </Banner>
      ))}
    </>
  );
}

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

/** One's own sign-in: change password; set up, replace or renew the authenticator and backup codes; passkeys. */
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
  // Someone with an authenticator or a passkey shows a current code (or a backup code) to change their second factor.
  const needsCode = Boolean(mfa?.has_second_factor);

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
                {mfa.enrolled ? `Authenticator app on. ${mfa.backup_codes_left} backup code(s) left.`
                  : mfa.has_second_factor ? `You use a passkey. ${mfa.backup_codes_left} backup code(s) left.`
                  : mfa.required ? "Required for your role, not set up yet." : "Not set up."}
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
                  {needsCode ? (
                    <input className="input" aria-label="Current code from your authenticator app, or a backup code"
                      placeholder="Current code or backup code" value={currentCode} onChange={(e) => setCurrentCode(e.target.value)}
                      autoComplete="one-time-code" style={{ flexBasis: "100%" }} />
                  ) : null}
                  <button type="button" className="btn" disabled={busy || (needsCode && !currentCode.trim())}
                    onClick={() => void run(async () => { setSetup(await startMfaSetup(needsCode ? currentCode : undefined)); setCurrentCode(""); })}>
                    {mfa.enrolled ? "Move to a new phone" : "Set up authenticator app"}
                  </button>
                  {needsCode ? (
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

        {mfa && mfa.mode !== "off" ? <YourPasskeys status={mfa} /> : null}

        <YourSessions />
      </div>
    </Modal>
  );
}

/** One's own passkeys: a second step after the password (never instead of it), on a security key or a phone. Adding
 * or removing one asks for the password again (server rule); adding also asks for a current code once a second factor
 * is set up. Removing one signs out the person's other sessions. */
function YourPasskeys({ status }: { status: MfaStatus }) {
  const queryClient = useQueryClient();
  const list = useQuery({ queryKey: ["my-passkeys"], queryFn: myPasskeys });
  const [name, setName] = useState("");
  const [code, setCode] = useState("");
  const [codes, setCodes] = useState<string[] | null>(null);
  const [message, setMessage] = useState<{ ok: boolean; text: string } | null>(null);
  const [busy, setBusy] = useState(false);
  const keys: MyPasskey[] = list.data?.passkeys ?? [];
  const supported = passkeysSupported();

  const act = async (work: () => Promise<string>) => {
    setBusy(true);
    setMessage(null);
    try { setMessage({ ok: true, text: await work() }); } catch (err: any) { setMessage({ ok: false, text: err?.message || "That did not work" }); }
    finally {
      setBusy(false);
      await queryClient.invalidateQueries({ queryKey: ["my-passkeys"] });
      await queryClient.invalidateQueries({ queryKey: ["mfa-status"] });
    }
  };
  const add = (event: FormEvent) => {
    event.preventDefault();
    void act(async () => {
      const result = await addPasskey(name.trim(), status.has_second_factor ? code : undefined);
      setName(""); setCode("");
      if (result.backup_codes?.length) setCodes(result.backup_codes);
      return "Passkey added. Next time, use it after your password.";
    });
  };

  return (
    <section style={{ display: "grid", gap: 10 }}>
      <h3 style={{ margin: 0 }}>Passkeys</h3>
      <p className="muted" style={{ margin: 0 }}>
        A passkey is a second step after your password, like the authenticator app. Use a security key or your own phone.
        {list.data?.this_computer_allowed ? " An exception lets you also use a passkey saved on your own assigned computer."
          : " Passkeys saved on a shared ward computer are not allowed."}
      </p>
      {!status.passkeys_available ? <p style={{ margin: 0 }}>Not switched on for this hospital.</p> : null}
      {list.isError ? <Banner tone="danger" role="alert">Your passkeys could not be loaded.</Banner> : null}
      {keys.length ? (
        <ul style={{ listStyle: "none", padding: 0, margin: 0, display: "grid", gap: 8 }}>
          {keys.map((k) => (
            <li key={k.id} style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
              <span>
                <b>{k.name}</b>{" · "}{k.kind === "this_computer" ? "Saved on a computer" : "Security key or phone"}
                {k.needs_review ? <> · <b>Blocked: it may have been copied. Ask an Admin.</b></> : null}
                <br />
                <span className="muted">Added {when(k.created_at)} · {k.last_used_at ? `last used ${when(k.last_used_at)}` : "not used yet"}</span>
              </span>
              <button type="button" className="btn btn-sm" disabled={busy}
                onClick={() => {
                  if (!window.confirm(`Remove the passkey "${k.name}"? Your other sessions are signed out.`)) return;
                  // The last second factor needs more than the password (server rule): a code, or the passkey itself.
                  const last = !status.enrolled && keys.length === 1;
                  const proof = last ? window.prompt("This is your last second factor. Enter a backup code, or leave this "
                    + "empty and press OK to confirm with this passkey.") : null;
                  if (last && proof === null) return;
                  void act(async () => {
                    if (!last) await removePasskey(k.id);
                    else if (proof!.trim()) await removePasskey(k.id, proof!.trim());
                    else await removePasskeyWithPasskey(k.id);
                    return "Passkey removed. Your other sessions were signed out.";
                  });
                }}>
                Remove
              </button>
            </li>
          ))}
        </ul>
      ) : list.isSuccess ? <p className="muted" style={{ margin: 0 }}>No passkeys yet.</p> : null}
      {status.passkeys_available ? (
        supported ? (
          <form onSubmit={add} style={{ display: "flex", gap: 8, flexWrap: "wrap" }}>
            <input className="input" aria-label="Passkey name" placeholder="Name, e.g. Blue security key" value={name}
              onChange={(e) => setName(e.target.value)} maxLength={64} style={{ flex: "1 1 200px" }} />
            {status.has_second_factor ? (
              <input className="input" aria-label="Current code from your authenticator app, or a backup code"
                placeholder="Current code or backup code" value={code} onChange={(e) => setCode(e.target.value)}
                autoComplete="one-time-code" style={{ flex: "1 1 200px" }} required />
            ) : null}
            <button type="submit" className="btn" disabled={busy}>Add passkey</button>
          </form>
        ) : <p style={{ margin: 0 }}>This browser cannot use passkeys.</p>
      ) : null}
      {codes ? <BackupCodes codes={codes} /> : null}
      {message ? <Banner tone={message.ok ? "success" : "danger"} role={message.ok ? "status" : "alert"}>{message.text}</Banner> : null}
    </section>
  );
}

const METHOD_LABELS: Record<string, string> = {
  password: "Password",
  password_totp: "Password + authenticator app",
  password_backup_code: "Password + backup code",
  password_passkey: "Password + passkey",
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

type AccountRow = { id: string; name: string; role: string; has_password: boolean; mfa_enrolled: boolean; mfa_required: boolean;
  passkeys: number; passkeys_needing_review: number; is_self: boolean; operator_only?: boolean };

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
    if (!window.confirm(`Reset ${row.name}'s authenticator and passkeys? They are signed out everywhere and set them up again.`)) return;
    // Recorded in the audit trail (ASVS 6.4.4). Not an ID number: say how, not the number itself.
    const check = window.prompt(`How did you confirm this is really ${row.name}? For example: in person, hospital ID badge checked. Do not type ID numbers.`);
    if (check === null) return;
    setMessage(null);
    try {
      await post(`/accounts/${encodeURIComponent(row.id)}/mfa-reset`, check.trim() ? { identity_check: check.trim() } : undefined);
      setMessage({ ok: true, text: `${row.name}'s authenticator and passkeys were reset and their sessions ended.` });
      await queryClient.invalidateQueries({ queryKey: ["accounts"] });
    } catch (err: any) { setMessage({ ok: false, text: err?.message || "Nothing was reset" }); }
  };

  return (
    <section className="his-box ins-section" aria-labelledby="sign-in-help">
      <h2 id="sign-in-help" className="his-box-title">Sign-in help</h2>
      <p className="muted" style={{ marginTop: 0 }}>For someone who forgot their password or lost their phone. Hand a reset code over in person only.
        Senior Doctor and Admin accounts are recovered by the server operator, not here.</p>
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
              <td>
                {[row.mfa_enrolled ? "Authenticator app" : null, row.passkeys ? `${row.passkeys} passkey(s)` : null].filter(Boolean).join(" + ")
                  || (row.mfa_required ? "Required, not set up" : "Off")}
                {row.passkeys_needing_review ? <><br /><b>{row.passkeys_needing_review} passkey(s) blocked for review</b></> : null}
              </td>
              <td style={{ textAlign: "right", whiteSpace: "nowrap" }}>
                {row.is_self ? <span className="muted">You</span>
                  : row.operator_only ? <span className="muted">Operator recovery only</span> : (<>
                  <button type="button" className="btn btn-sm" onClick={() => void issue(row)}>Reset code</button>{" "}
                  {row.mfa_enrolled || row.passkeys ? <button type="button" className="btn btn-sm" onClick={() => void resetMfa(row)}>Reset authenticator and passkeys</button> : null}
                </>)}
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </section>
  );
}
