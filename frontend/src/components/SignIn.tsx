import { useState } from "react";
import { useMutation, useQuery } from "@tanstack/react-query";
import { ApiError, get, post, type SignedInUser } from "../api";

type SignedIn = { user: SignedInUser; allowed_actions: string[] };

/** SEC-01: username and password. Demo quick sign-in appears only when the server offers it
 * (MEDIBYTES_DEMO in development); elsewhere GET /auth/demo-users does not exist. */
export function SignIn({ onSignedIn }: { onSignedIn: (user: SignedInUser) => void }) {
  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");
  const demo = useQuery<{ users: SignedInUser[] }>({
    queryKey: ["auth-demo-users"],
    queryFn: () => get("/auth/demo-users"),
    retry: false,
  });
  const login = useMutation({
    mutationFn: (body: { username: string; password: string } | { user_id: string }) =>
      post<SignedIn>("user_id" in body ? "/auth/demo-login" : "/auth/login", body),
    onSuccess: (data) => onSignedIn(data.user),
  });
  const error = login.error instanceof ApiError ? login.error.message : login.error ? "Sign-in failed. Try again." : "";

  return (
    <main className="page" id="main-content" style={{ maxWidth: 420, margin: "10vh auto" }}>
      <section className="his-box">
        <h1 className="his-box-title">Sign in to MediBytes HMS</h1>
        <form
          onSubmit={(e) => {
            e.preventDefault();
            login.mutate({ username, password });
          }}
        >
          <label className="field-label" htmlFor="signin-username">Username</label>
          <input id="signin-username" className="input" autoComplete="username" value={username}
            onChange={(e) => setUsername(e.target.value)} autoFocus required />
          <label className="field-label mt-2" htmlFor="signin-password">Password</label>
          <input id="signin-password" type="password" className="input" autoComplete="current-password" value={password}
            onChange={(e) => setPassword(e.target.value)} required />
          {error ? <div className="error-box mt-2" role="alert">{error}</div> : null}
          <div className="button-row mt-3">
            <button type="submit" className="btn btn-primary" disabled={login.isPending}>Sign in</button>
          </div>
        </form>
        {demo.data?.users.length ? (
          <div className="mt-3">
            <p className="small muted">Demo staff (development only):</p>
            <div className="button-row">
              {demo.data.users.map((u) => (
                <button key={u.id} type="button" className="btn" disabled={login.isPending}
                  onClick={() => login.mutate({ user_id: u.id })}>{u.name}</button>
              ))}
            </div>
          </div>
        ) : null}
      </section>
    </main>
  );
}
