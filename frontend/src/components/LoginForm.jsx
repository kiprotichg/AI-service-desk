import { useState } from "react";
import { api } from "../api/client.js";
import { CloseIcon } from "./Icons.jsx";

/**
 * Shared agent sign-in, for people whose own account has no Agent tools access.
 * Only a super admin can reset this password (Settings > Agent login password).
 */
export default function LoginForm({ onLogin, onClose }) {
  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

  async function submitLogin(e) {
    e.preventDefault();
    setBusy(true);
    setError("");
    try {
      onLogin(await api.login(username.trim(), password));
    } catch (err) {
      setPassword("");
      setError(err.message);
    } finally {
      setBusy(false);
    }
  }

  return (
    <form className="card start" onSubmit={submitLogin}>
      <div className="card-head">
        <h2>Agent sign in</h2>
        {onClose && (
          <button type="button" className="icon-btn" onClick={onClose} aria-label="Close agent sign in"
            title="Close">
            <CloseIcon />
          </button>
        )}
      </div>
      <p className="muted">Tickets and analytics are for support agents. Sign in with the agent
        login, or ask a super admin to give your account access.</p>
      <label htmlFor="username">Username</label>
      <input id="username" value={username} onChange={(e) => setUsername(e.target.value)}
        autoComplete="username" required />
      <label htmlFor="password">Password</label>
      <input id="password" type="password" value={password}
        onChange={(e) => setPassword(e.target.value)} autoComplete="current-password" required />
      <button type="submit" className="primary" disabled={busy}>
        {busy ? "Signing in…" : "Sign in"}
      </button>
      {error && <p className="error" role="alert">{error}</p>}
      <p className="muted small-hint">Forgot the password? Only a super admin can reset it.</p>
    </form>
  );
}
