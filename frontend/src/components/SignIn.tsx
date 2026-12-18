import { useEffect, useState, type FormEvent } from "react";
import { Panel } from "./ui/primitives";
import { demoSignIn, localDemoRoles, session, signIn, signOut, type DemoRole, type SignedInUser } from "../api";

/** Staff sign-in. The server checks the password and keeps who signed in in a signed cookie. */
export function SignIn({ onSignedIn }: { onSignedIn: (user: SignedInUser) => void }) {
  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  // undefined: asking the server. null: not offered (the normal case). A list: local development, one click per role.
  const [demoRoles, setDemoRoles] = useState<DemoRole[] | null | undefined>(undefined);
  useEffect(() => { void localDemoRoles().then(setDemoRoles); }, []);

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
      onSignedIn(await signIn(username, password));
    } catch (err: any) {
      setError(err?.message || "Sign-in failed");
      setPassword("");
    } finally {
      setBusy(false);
    }
  };

  if (demoRoles === undefined) return null;
  if (demoRoles) {
    return (
      <main id="main-content" style={{ maxWidth: 420, margin: "12vh auto", padding: 16 }}>
        <Panel title="Choose a demo role" sub="Local development only. Synthetic data, no password." padded>
          <div style={{ display: "grid", gap: 10 }}>
            {demoRoles.map((role) => (
              <button key={role.key} type="button" className="btn btn-primary" disabled={busy} onClick={() => void chooseRole(role.key)}>{role.label}</button>
            ))}
          </div>
          {error ? <div className="error-box" role="alert" style={{ marginTop: 14 }}>{error}</div> : null}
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
              autoComplete="username" autoFocus required />
          </div>
          <div>
            <label className="field-label" htmlFor="signin-password">Password</label>
            <input id="signin-password" className="input" type="password" value={password} onChange={(e) => setPassword(e.target.value)}
              autoComplete="current-password" required />
          </div>
          {error ? <div className="error-box" role="alert">{error}</div> : null}
          <button type="submit" className="btn btn-primary" disabled={busy}>
            {busy ? <span className="spinner" /> : null} Sign in
          </button>
        </form>
      </Panel>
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
