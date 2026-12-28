import { useState, type FormEvent } from "react";
import { Link, Navigate, useLocation, useNavigate } from "react-router-dom";
import { api } from "../api/client";
import { failureMessage } from "../api/errors";
import { useAuth } from "../auth/authStore";
import { PASSWORD_HINT, validateNewPassword } from "../auth/validate";
import { RecoveryCodeSaver } from "../components/RecoveryCodeSaver";
import { paths } from "../routes";

interface Form {
  username: string;
  code: string;
  password: string;
  confirm: string;
}

type Errors = Partial<Record<keyof Form, string>>;

const FIELD_IDS: Record<keyof Form, string> = {
  username: "reset-username",
  code: "reset-code",
  password: "reset-password",
  confirm: "reset-confirm",
};

/**
 * Forgotten password: username, recovery code and a new password (no login, no e-mail). On
 * success the API sends a new code, shown once like the first, then the user logs in.
 */
export function ForgotPasswordPage() {
  const { user } = useAuth();
  const navigate = useNavigate();
  const location = useLocation();

  const [form, setForm] = useState<Form>({ username: "", code: "", password: "", confirm: "" });
  const [errors, setErrors] = useState<Errors>({});
  const [showPassword, setShowPassword] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  /** The new recovery code after a reset; memory only. */
  const [newCode, setNewCode] = useState<string | null>(null);

  // Logged in: the password is changed on the History page instead.
  if (user && !newCode) return <Navigate to={paths.history()} replace />;

  if (newCode) {
    return (
      <div className="page auth-page">
        <RecoveryCodeSaver
          code={newCode}
          username={form.username.trim()}
          heading="h1"
          intro="Your password has been changed. Your old recovery code no longer works: here is a new one."
          doneLabel="Continue to log in"
          onDone={() => navigate(paths.login(), { replace: true, state: location.state })}
        />
      </div>
    );
  }

  const set = (field: keyof Form) => (e: { target: { value: string } }) => setForm((f) => ({ ...f, [field]: e.target.value }));

  async function onSubmit(event: FormEvent) {
    event.preventDefault();
    if (busy) return;
    const found: Errors = {
      ...(form.username.trim() ? {} : { username: "Enter your username." }),
      ...(form.code.trim() ? {} : { code: "Enter your recovery code." }),
      ...validateNewPassword(form.password, form.confirm),
    };
    setErrors(found);
    setError(null);
    const first = (Object.keys(FIELD_IDS) as (keyof Form)[]).find((k) => found[k]);
    if (first) {
      document.getElementById(FIELD_IDS[first])?.focus();
      return;
    }
    setBusy(true);
    try {
      const { recovery_code: code } = await api.resetPassword(form.username.trim(), form.code.trim(), form.password);
      setNewCode(code);
    } catch (err) {
      setError(failureMessage(err));
    } finally {
      setBusy(false);
    }
  }

  const describe = (field: keyof Form, hint?: boolean) => {
    const ids = [hint ? `${FIELD_IDS[field]}-hint` : null, errors[field] ? `${FIELD_IDS[field]}-error` : null];
    const describedBy = ids.filter(Boolean).join(" ");
    return {
      id: FIELD_IDS[field],
      "aria-invalid": errors[field] ? true : undefined,
      "aria-describedby": describedBy || undefined,
    };
  };

  const fieldError = (field: keyof Form) =>
    errors[field] && (
      <p id={`${FIELD_IDS[field]}-error`} className="field-error">
        {errors[field]}
      </p>
    );

  return (
    <div className="page auth-page">
      <h1>Forgot your password?</h1>
      <p className="lead">Enter your username, the recovery code you saved when you created your account, and a new password.</p>

      <form className="auth-form" onSubmit={onSubmit} noValidate aria-label="Reset your password">
        <div className="field">
          <label htmlFor={FIELD_IDS.username} className="label">
            Username
          </label>
          <input
            {...describe("username")}
            className="input"
            value={form.username}
            onChange={set("username")}
            autoComplete="username"
            autoCapitalize="none"
            spellCheck={false}
            maxLength={20}
            autoFocus
          />
          {fieldError("username")}
        </div>

        <div className="field">
          <label htmlFor={FIELD_IDS.code} className="label">
            Recovery code
          </label>
          <input
            {...describe("code", true)}
            className="input"
            value={form.code}
            onChange={set("code")}
            autoComplete="off"
            autoCapitalize="characters"
            spellCheck={false}
            maxLength={40}
          />
          <p id={`${FIELD_IDS.code}-hint`} className="field-hint">
            16 letters and numbers, for example 7KQ2-M9XD-4TRP-WB6H. Dashes, spaces and lower case are fine.
          </p>
          {fieldError("code")}
        </div>

        <div className="field">
          <label htmlFor={FIELD_IDS.password} className="label">
            New password
          </label>
          <input
            {...describe("password", true)}
            className="input"
            type={showPassword ? "text" : "password"}
            value={form.password}
            onChange={set("password")}
            autoComplete="new-password"
          />
          <p id={`${FIELD_IDS.password}-hint`} className="field-hint">
            {PASSWORD_HINT}
          </p>
          {fieldError("password")}
        </div>

        <div className="field">
          <label htmlFor={FIELD_IDS.confirm} className="label">
            Confirm new password
          </label>
          <input
            {...describe("confirm")}
            className="input"
            type={showPassword ? "text" : "password"}
            value={form.confirm}
            onChange={set("confirm")}
            autoComplete="new-password"
          />
          {fieldError("confirm")}
          <label className="checkbox">
            <input type="checkbox" checked={showPassword} onChange={(e) => setShowPassword(e.target.checked)} />
            Show passwords
          </label>
        </div>

        {error && (
          <p className="notice" role="alert">
            {error}
          </p>
        )}

        <button className="btn" type="submit" disabled={busy}>
          {busy ? "Changing password…" : "Change password"}
        </button>
      </form>

      <h2>No recovery code?</h2>
      <p>
        We can't check that the account is yours without it, so we can't reset the password. You can{" "}
        <Link to={paths.register()} state={location.state}>
          create a new account
        </Link>{" "}
        with a different username.
      </p>

      <p className="auth-switch">
        Remembered it?{" "}
        <Link to={paths.login()} state={location.state}>
          Log in
        </Link>
      </p>
    </div>
  );
}
