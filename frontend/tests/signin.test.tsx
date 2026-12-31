import { screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import App from "../src/App";
import { session } from "../src/api";
import { SignIn, UnknownRole } from "../src/components/SignIn";
import { show } from "./app";
import { server } from "./server";

const USER = { id: "u_arjun", name: "Dr. Arjun Rao", role: "senior_doctor", home: "/dashboard" };
const open = () => { const done = vi.fn(); return { done, ...show(<SignIn onSignedIn={done} />) }; };
type User = ReturnType<typeof open>["user"];
async function enter(user: User) {
  await user.type(screen.getByLabelText("User name or email"), "arjun");
  await user.type(screen.getByLabelText("Password"), "a long test password");
  await user.click(screen.getByRole("button", { name: "Sign in" }));
}

beforeEach(() => server.on("GET /auth/demo", { enabled: false }));

describe("sign-in", () => {
  it("does not take the focus when the page loads", () => {
    open();
    expect(document.activeElement).toBe(document.body);
  });

  it("sends the name and password and opens the app", async () => {
    server.on("POST /auth/login", { user: USER });
    const { user, done } = open();
    await enter(user);
    expect(done).toHaveBeenCalledWith(USER);
    const [call] = server.sent("POST /auth/login");
    expect(call.body).toEqual({ username: "arjun", password: "a long test password" });
    expect(call.headers.get("X-Requested-With")).toBe("MediBytes");
  });

  it("shows the server's reason and empties the password when refused", async () => {
    server.on("POST /auth/login", { detail: "Wrong user name or password" }, 401);
    const { user, done } = open();
    await enter(user);
    expect((await screen.findByRole("alert")).textContent).toBe("Wrong user name or password");
    expect(screen.getByLabelText("Password")).toHaveProperty("value", "");
    expect(done).not.toHaveBeenCalled();
  });

  it("asks for a code, with the cursor in it, and goes on when it is right", async () => {
    server.on("POST /auth/login", { mfa: "verify" });
    server.on("POST /auth/login/mfa", { user: USER });
    const { user, done } = open();
    await enter(user);
    const code = await screen.findByLabelText("Code (or a backup code)");
    await waitFor(() => expect(document.activeElement).toBe(code));
    await user.type(code, "123456");
    await user.click(screen.getByRole("button", { name: "Continue" }));
    expect(done).toHaveBeenCalledWith(USER);
    expect(server.sent("POST /auth/login/mfa")[0].body).toEqual({ code: "123456" });
  });

  it("goes back to the password when the first step ran out of time", async () => {
    server.on("POST /auth/login", { mfa: "verify" });
    server.on("POST /auth/login/mfa", { detail: "Too late. Sign in again." }, 401);
    const { user } = open();
    await enter(user);
    await user.type(await screen.findByLabelText("Code (or a backup code)"), "000000");
    await user.click(screen.getByRole("button", { name: "Continue" }));
    const name = await screen.findByLabelText("User name or email");
    await waitFor(() => expect(document.activeElement).toBe(name));
    expect(screen.getByRole("alert").textContent).toBe("Too late. Sign in again.");
  });

  it("sets up an authenticator and shows the backup codes once", async () => {
    server.on("POST /auth/login", { mfa: "setup", secret: "ABCDEFGH", uri: "otpauth://totp/test" });
    server.on("POST /auth/login/mfa", { user: USER, backup_codes: ["one-1", "two-2"] });
    const { user, done } = open();
    await enter(user);
    expect(await screen.findByText("ABCD EFGH")).toBeTruthy();
    await user.type(screen.getByLabelText("Code shown by the app"), "123456");
    await user.click(screen.getByRole("button", { name: "Continue" }));
    expect((await screen.findAllByRole("listitem")).map((li) => li.textContent)).toEqual(["one-1", "two-2"]);
    expect(done).not.toHaveBeenCalled();
    await user.click(screen.getByRole("button", { name: "I have saved them" }));
    expect(done).toHaveBeenCalledWith(USER);
  });

  it("sets a new password with a reset code", async () => {
    const { user } = open();
    await user.click(screen.getByRole("button", { name: "Use a reset code" }));
    const name = screen.getByLabelText("User name or email");
    await waitFor(() => expect(document.activeElement).toBe(name));
    await user.type(name, "arjun");
    await user.type(screen.getByLabelText("Reset code"), "code-1");
    await user.type(screen.getByLabelText(/New password/), "another long password");
    server.on("POST /auth/reset", { detail: "That code has expired" }, 400);
    await user.click(screen.getByRole("button", { name: "Set new password" }));
    expect((await screen.findByRole("alert")).textContent).toBe("That code has expired");
    server.on("POST /auth/reset", { ok: true });
    await user.type(screen.getByLabelText(/New password/), "another long password");
    await user.click(screen.getByRole("button", { name: "Set new password" }));
    expect(await screen.findByText(/Your password was changed/)).toBeTruthy();
    expect(server.sent("POST /auth/reset")[1].body).toEqual({ username: "arjun", code: "code-1", new_password: "another long password" });
    await user.click(screen.getByRole("button", { name: "Sign in" }));
    expect(screen.getByRole("heading", { name: "Sign in to MediBytes HMS" })).toBeTruthy();
  });

  it("goes back from the reset form", async () => {
    const { user } = open();
    await user.click(screen.getByRole("button", { name: "Use a reset code" }));
    await user.click(screen.getByRole("button", { name: "Back" }));
    expect(screen.getByRole("button", { name: "Sign in" })).toBeTruthy();
  });

  it("offers one-click test logins only when the server allows them", async () => {
    server.on("GET /auth/demo", { enabled: true, roles: [{ key: "nurse", label: "Nurse", user_id: "u_anita" }] });
    server.on("POST /auth/demo", { detail: "Not on this server" }, 403);
    const { user, done } = open();
    await user.click(await screen.findByRole("button", { name: "Login as Nurse" }));
    expect((await screen.findByRole("alert")).textContent).toBe("Not on this server");
    server.on("POST /auth/demo", { user: USER });
    await user.click(screen.getByRole("button", { name: "Login as Nurse" }));
    await waitFor(() => expect(done).toHaveBeenCalledWith(USER));
    expect(server.sent("POST /auth/demo")[1].body).toEqual({ role: "nurse" });
  });
});

describe("who may see the app", () => {
  it("shows sign-in when no one is signed in", async () => {
    server.on("GET /auth/me", { detail: "Not signed in" }, 401);
    show(<App />, "/patients");
    expect(await screen.findByRole("heading", { name: "Sign in to MediBytes HMS" })).toBeTruthy();
  });

  it("gives a role it does not know no pages at all", async () => {
    server.on("GET /auth/me", { user: { ...USER, role: "gardener" } });
    show(<App />, "/patients");
    expect(await screen.findByRole("heading", { name: "No screens for this account" })).toBeTruthy();
    expect(screen.getByText(/\(gardener\)/)).toBeTruthy();
  });

  it("signs out from there", async () => {
    session.setPatient("pat_ravi");
    const { user } = show(<UnknownRole />);
    await user.click(screen.getByRole("button", { name: "Sign out" }));
    await waitFor(() => expect(session.signedIn()).toBeNull());
    expect(server.sent("POST /auth/logout")).toHaveLength(1);
    expect(session.patient()).toBeNull();
  });
});
