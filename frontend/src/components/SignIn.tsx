import { useEffect, useRef, useState, type FormEvent } from "react";
import { Panel } from "./ui/primitives";
import {
  demoSignIn, finishSignIn, finishSignInWithPasskey, localDemoRoles, passkeysSupported, resetPasswordWithCode, session, signIn,
  signOut, type DemoRole, type SignedInUser,
} from "../api";

type Step =
  | { kind: "password" }
  | { kind: "code"; passkey: boolean }
  | { kind: "setup"; secret: string; uri: string }
  | { kind: "backup"; user: SignedInUser; codes: string[] }
  | { kind: "reset"; done?: boolean };

/** Staff sign-in. The server checks the password and keeps who signed in in a signed cookie. With two-step sign-in
 * on, a code from an authenticator app (or a backup code), or a passkey, follows the password; staff who must use one
 * and have not set it up do so here. "Use a reset code" sets a new password with a one-time code an Admin handed over. */
export function SignIn({ onSignedIn }: { onSignedIn: (user: SignedInUser) => void }) {
  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");
  const [code, setCode] = useState("");
  const [step, setStep] = useState<Step>({ kind: "password" });
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  // undefined: asking the server. null: not offered (the normal case). A list: local development, one click per role
  // shown under the password form, which is always there.
  const [demoRoles, setDemoRoles] = useState<DemoRole[] | null | undefined>(undefined);
  useEffect(() => { void localDemoRoles().then(setDemoRoles); }, []);
  // Each step replaces the form the user was in, so its first field takes focus. Not on page load.
  const shownStep = useRef(step.kind);
  useEffect(() => {
    if (shownStep.current === step.kind) return;
    shownStep.current = step.kind;
    document.querySelector<HTMLInputElement>("#main-content input")?.focus();
  }, [step.kind]);

  const chooseRole = async (key: string) => {
    setBusy(true);
    setError(null);
    try {
      onSignedIn(await demoSignIn(key));
    } catch (err: any) {
      setError(err?.message || "Sign-in failed");
    } finally {
      setBusy(false);
    }
  };

  const submit = async (event: FormEvent) => {
    event.preventDefault();
    setBusy(true);
    setError(null);
    try {
      const result = await signIn(username, password);
      setPassword("");
      if ("user" in result) onSignedIn(result.user);
      else setStep(result.mfa === "setup" ? { kind: "setup", secret: result.secret, uri: result.uri }
        : { kind: "code", passkey: Boolean(result.passkey) && passkeysSupported() });
    } catch (err: any) {
      setError(err?.message || "Sign-in failed");
      setPassword("");
    } finally {
      setBusy(false);
    }
  };

  const submitCode = async (event: FormEvent) => {
    event.preventDefault();
    setBusy(true);
    setError(null);
    try {
      const result = await finishSignIn(code);
      if (result.backup_codes?.length) setStep({ kind: "backup", user: result.user, codes: result.backup_codes });
      else onSignedIn(result.user);
    } catch (err: any) {
      setError(err?.message || "Sign-in failed");
      if (err?.status === 401 && /sign in again/i.test(err?.message || "")) setStep({ kind: "password" });
    } finally {
      setCode("");
      setBusy(false);
    }
  };

  const usePasskey = async () => {
    setBusy(true);
    setError(null);
    try {
      onSignedIn((await finishSignInWithPasskey()).user);
    } catch (err: any) {
      setError(err?.message || "Sign-in failed");
      if (err?.status === 401 && /sign in again/i.test(err?.message || "")) setStep({ kind: "password" });
    } finally {
      setBusy(false);
    }
  };

  const submitReset = async (event: FormEvent) => {
    event.preventDefault();
    setBusy(true);
    setError(null);
    try {
      await resetPasswordWithCode(username, code, password);
      setStep({ kind: "reset", done: true });
    } catch (err: any) {
      setError(err?.message || "The password was not changed");
    } finally {
      setPassword("");
      setBusy(false);
    }
  };

  const back = () => { setStep({ kind: "password" }); setError(null); setCode(""); setPassword(""); };
  const errorBox = error ? <div className="error-box" role="alert">{error}</div> : null;
  const codeField = (label: string) => (
    <div>
      <label className="field-label" htmlFor="signin-code">{label}</label>
      <input id="signin-code" className="input" value={code} onChange={(e) => setCode(e.target.value)}
        autoComplete="one-time-code" inputMode="text" required maxLength={64} />
    </div>
  );

  if (step.kind === "code" || step.kind === "setup") {
    return (
      <main id="main-content" style={{ maxWidth: 460, margin: "12vh auto", padding: 16 }}>
        <Panel title={step.kind === "setup" ? "Set up two-step sign-in" : "Two-step sign-in"}
          sub={step.kind === "setup" ? "Your role must use an authenticator app. This takes a minute, once." : "Enter the 6-digit code from your authenticator app."} padded>
          <form onSubmit={submitCode} style={{ display: "grid", gap: 14 }}>
            {step.kind === "setup" ? (
              <div style={{ display: "grid", gap: 8 }}>
                <p style={{ margin: 0 }}>In your authenticator app, add an account with this setup key (or open the link on your phone):</p>
                <code style={{ fontSize: 15, wordBreak: "break-all", userSelect: "all" }}>{step.secret.replace(/(.{4})/g, "$1 ").trim()}</code>
                <a href={step.uri}>Open in authenticator app</a>
              </div>
            ) : null}
            {codeField(step.kind === "setup" ? "Code shown by the app" : "Code (or a backup code)")}
            {errorBox}
            <button type="submit" className="btn btn-primary" disabled={busy}>{busy ? <span className="spinner" /> : null} Continue</button>
            {step.kind === "code" && step.passkey ? (
              <button type="button" className="btn" onClick={() => void usePasskey()} disabled={busy}>
                Use your passkey (security key or phone) instead
              </button>
            ) : null}
            <button type="button" className="btn" onClick={back} disabled={busy}>Back</button>
          </form>
        </Panel>
      </main>
    );
  }

  if (step.kind === "backup") {
    return (
      <main id="main-content" style={{ maxWidth: 460, margin: "12vh auto", padding: 16 }}>
        <Panel title="Save your backup codes" sub="Each works once, if your phone is not at hand. They are shown only now." padded>
          <ol style={{ columns: 2, fontFamily: "monospace", margin: "0 0 14px" }}>{step.codes.map((c) => <li key={c}>{c}</li>)}</ol>
          <button type="button" className="btn btn-primary" onClick={() => onSignedIn(step.user)}>I have saved them</button>
        </Panel>
      </main>
    );
  }

  if (step.kind === "reset") {
    return (
      <main id="main-content" style={{ maxWidth: 460, margin: "12vh auto", padding: 16 }}>
        <Panel title="Set a new password with a reset code" sub="An Admin gives you a one-time code in person. It lasts 15 minutes." padded>
          {step.done ? (
            <div style={{ display: "grid", gap: 14 }}>
              <p style={{ margin: 0 }}>Your password was changed. Sign in with the new one.</p>
              <button type="button" className="btn btn-primary" onClick={back}>Sign in</button>
            </div>
          ) : (
            <form onSubmit={submitReset} style={{ display: "grid", gap: 14 }}>
              <div>
                <label className="field-label" htmlFor="reset-user">User name or email</label>
                <input id="reset-user" className="input" value={username} onChange={(e) => setUsername(e.target.value)} autoComplete="username" required />
              </div>
              {codeField("Reset code")}
              <div>
                <label className="field-label" htmlFor="reset-password">New password (at least 15 characters)</label>
                <input id="reset-password" className="input" type="password" value={password} onChange={(e) => setPassword(e.target.value)}
                  autoComplete="new-password" minLength={15} required />
              </div>
              {errorBox}
              <button type="submit" className="btn btn-primary" disabled={busy}>{busy ? <span className="spinner" /> : null} Set new password</button>
              <button type="button" className="btn" onClick={back} disabled={busy}>Back</button>
            </form>
          )}
        </Panel>
      </main>
    );
  }

  return (
    <main id="main-content" style={{ maxWidth: 420, margin: "12vh auto", padding: 16 }}>
      <Panel title="Sign in to MediBytes HMS" sub="Every action is recorded under the person who signs in." padded>
        <form onSubmit={submit} style={{ display: "grid", gap: 14 }}>
          <div>
            <label className="field-label" htmlFor="signin-user">User name or email</label>
            <input id="signin-user" className="input" value={username} onChange={(e) => setUsername(e.target.value)}
              autoComplete="username" required />
          </div>
          <div>
            <label className="field-label" htmlFor="signin-password">Password</label>
            <input id="signin-password" className="input" type="password" value={password} onChange={(e) => setPassword(e.target.value)}
              autoComplete="current-password" required />
          </div>
          {errorBox}
          <button type="submit" className="btn btn-primary" disabled={busy}>
            {busy ? <span className="spinner" /> : null} Sign in
          </button>
          <button type="button" className="btn btn-sm" onClick={() => { setStep({ kind: "reset" }); setError(null); setPassword(""); }}>
            Use a reset code
          </button>
        </form>
      </Panel>
      {demoRoles ? (
        // Shown only when the server says this is local development; the server checks again on every click.
        <Panel className="mt-3" title="Local test logins" sub="Local development only. Synthetic data, no password." padded>
          <div style={{ display: "grid", gap: 10 }}>
            {demoRoles.map((role) => (
              <button key={role.key} type="button" className="btn" disabled={busy} onClick={() => void chooseRole(role.key)}>Login as {role.label}</button>
            ))}
          </div>
        </Panel>
      ) : null}
    </main>
  );
}

/** Signed in, but with a role this app has no screens for: no pages are shown, only sign-out. */
export function UnknownRole() {
  const user = session.signedIn();
  return (
    <main id="main-content" style={{ maxWidth: 420, margin: "12vh auto", padding: 16 }}>
      <Panel title="No screens for this account" padded>
        <p style={{ marginTop: 0 }}>
          {user ? `${user.name} is signed in` : "You are signed in"}, but this account&apos;s role
          {user?.role ? ` (${user.role})` : ""} has no screens in MediBytes HMS. Ask an Admin to check the account&apos;s role.
        </p>
        <button type="button" className="btn" onClick={() => void signOut()}>Sign out</button>
      </Panel>
    </main>
  );
}
