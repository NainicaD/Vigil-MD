import { useState, type FormEvent } from "react";
import { Link, Navigate, useLocation, useNavigate } from "react-router-dom";
import { failureMessage } from "../api/errors";
import { useAuth } from "../auth/authStore";
import { paths, returnPath } from "../routes";

export const LOGIN_EMPTY_MESSAGE = "Enter your username and password.";

export function LoginPage() {
  const { user, login } = useAuth();
  const navigate = useNavigate();
  const location = useLocation();
  const next = returnPath(location.state);

  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");
  const [showPassword, setShowPassword] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  if (user && !busy) return <Navigate to={next} replace />;

  async function onSubmit(event: FormEvent) {
    event.preventDefault();
    if (busy) return;
    if (!username.trim() || !password) {
      setError(LOGIN_EMPTY_MESSAGE);
      return;
    }
    setBusy(true);
    setError(null);
    try {
      await login(username.trim(), password);
      navigate(next, { replace: true });
    } catch (err) {
      setError(failureMessage(err));
      setBusy(false);
    }
  }

  return (
    <div className="page auth-page">
      <h1>Log in</h1>
      <p className="lead">Log in to your Vigil MD account.</p>

      <form className="auth-form" onSubmit={onSubmit} noValidate aria-label="Log in">
        <div className="field">
          <label htmlFor="login-username" className="label">
            Username
          </label>
          <input
            id="login-username"
            className="input"
            value={username}
            onChange={(e) => setUsername(e.target.value)}
            autoComplete="username"
            autoCapitalize="none"
            spellCheck={false}
            maxLength={20}
            autoFocus
          />
        </div>

        <div className="field">
          <label htmlFor="login-password" className="label">
            Password
          </label>
          <input
            id="login-password"
            className="input"
            type={showPassword ? "text" : "password"}
            value={password}
            onChange={(e) => setPassword(e.target.value)}
            autoComplete="current-password"
          />
          <label className="checkbox">
            <input type="checkbox" checked={showPassword} onChange={(e) => setShowPassword(e.target.checked)} />
            Show password
          </label>
          <p className="field-hint">
            <Link to={paths.forgotPassword()} state={location.state}>
              Forgot password?
            </Link>
          </p>
        </div>

        {error && (
          <p className="notice" role="alert">
            {error}
          </p>
        )}

        <button className="btn" type="submit" disabled={busy}>
          {busy ? "Logging in…" : "Log in"}
        </button>
      </form>

      <p className="auth-switch">
        New to Vigil MD?{" "}
        <Link to={paths.register()} state={location.state}>
          Create an account
        </Link>
      </p>
    </div>
  );
}
