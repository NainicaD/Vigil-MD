import { useState, type FormEvent } from "react";
import { Link, Navigate, useLocation, useNavigate } from "react-router-dom";
import { failureMessage } from "../api/errors";
import { AccountCreatedError, useAuth } from "../auth/authStore";
import { RecoveryCodeSaver } from "../components/RecoveryCodeSaver";
import { SIGNUP_PRIVACY } from "../auth/privacy";
import {
  FULL_NAME_MAX_LENGTH,
  PASSWORD_HINT,
  usernameChecks,
  validateRegister,
  type RegisterErrors,
  type RegisterForm,
} from "../auth/validate";
import { paths, returnPath } from "../routes";

const FIELD_IDS: Record<keyof RegisterForm, string> = {
  username: "register-username",
  fullName: "register-full-name",
  password: "register-password",
  confirm: "register-confirm",
};

export function RegisterPage() {
  const { user, register } = useAuth();
  const navigate = useNavigate();
  const location = useLocation();
  const next = returnPath(location.state);

  const [form, setForm] = useState<RegisterForm>({ username: "", fullName: "", password: "", confirm: "" });
  const [errors, setErrors] = useState<RegisterErrors>({});
  const [showPassword, setShowPassword] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [created, setCreated] = useState(false);
  const [busy, setBusy] = useState(false);
  /** The new account's recovery code, shown once before going on; memory only. */
  const [code, setCode] = useState<string | null>(null);
  const [codeSaved, setCodeSaved] = useState(false);

  if (user && !busy && !code) return <Navigate to={next} replace />;

  if (code && !codeSaved) {
    return (
      <div className="page auth-page">
        <RecoveryCodeSaver
          code={code}
          username={form.username.trim()}
          heading="h1"
          intro="Your account has been created."
          doneLabel={created ? "Continue to log in" : "Continue"}
          onDone={() => {
            setCodeSaved(true);
            if (!created) navigate(next, { replace: true });
          }}
        />
      </div>
    );
  }

  if (created) {
    return (
      <div className="page auth-page">
        <h1>Create an account</h1>
        <p className="notice" role="status">
          Your account was created. Please{" "}
          <Link to={paths.login()} state={location.state}>
            log in
          </Link>
          .
        </p>
      </div>
    );
  }

  const set = (field: keyof RegisterForm) => (e: { target: { value: string } }) =>
    setForm((f) => ({ ...f, [field]: e.target.value }));

  async function onSubmit(event: FormEvent) {
    event.preventDefault();
    if (busy) return;
    const found = validateRegister(form);
    setErrors(found);
    setError(null);
    const first = (Object.keys(FIELD_IDS) as (keyof RegisterForm)[]).find((k) => found[k]);
    if (first) {
      document.getElementById(FIELD_IDS[first])?.focus();
      return;
    }
    setBusy(true);
    try {
      setCode(await register({ username: form.username.trim(), password: form.password, full_name: form.fullName.trim() || null }));
      setBusy(false);
    } catch (err) {
      if (err instanceof AccountCreatedError) {
        setCode(err.recoveryCode);
        setCreated(true);
      } else setError(failureMessage(err));
      setBusy(false);
    }
  }

  /** Props that tie a field to its hint and its error, for screen readers. */
  const describe = (field: keyof RegisterForm, hint?: boolean) => {
    const ids = [hint ? `${FIELD_IDS[field]}-hint` : null, errors[field] ? `${FIELD_IDS[field]}-error` : null];
    const describedBy = ids.filter(Boolean).join(" ");
    return {
      id: FIELD_IDS[field],
      "aria-invalid": errors[field] ? true : undefined,
      "aria-describedby": describedBy || undefined,
    };
  };

  const fieldError = (field: keyof RegisterForm) =>
    errors[field] && (
      <p id={`${FIELD_IDS[field]}-error`} className="field-error">
        {errors[field]}
      </p>
    );

  return (
    <div className="page auth-page">
      <h1>Create an account</h1>
      <p className="lead">{SIGNUP_PRIVACY}</p>

      <form className="auth-form" onSubmit={onSubmit} noValidate aria-label="Create an account">
        <div className="field">
          <label htmlFor={FIELD_IDS.username} className="label">
            Username
          </label>
          <input
            {...describe("username", true)}
            className="input"
            value={form.username}
            onChange={(e) => {
              set("username")(e);
              // A fixed username loses its old error as soon as it meets the rules.
              if (errors.username && usernameChecks(e.target.value).every((c) => c.met)) {
                setErrors((old) => ({ ...old, username: undefined }));
              }
            }}
            autoComplete="username"
            autoCapitalize="none"
            spellCheck={false}
            maxLength={20}
            autoFocus
          />
          <ul id={`${FIELD_IDS.username}-hint`} className="rule-list" aria-label="Username rules">
            {usernameChecks(form.username).map((check) => (
              <li key={check.id} className={check.met ? "rule met" : "rule"}>
                <span className="rule-mark" aria-hidden="true">
                  {check.met ? "✓" : "○"}
                </span>
                {check.label}
                <span className="visually-hidden">{check.met ? " (done)" : " (not yet)"}</span>
              </li>
            ))}
          </ul>
          {fieldError("username")}
        </div>

        <div className="field">
          <label htmlFor={FIELD_IDS.fullName} className="label">
            Full name <span className="muted">(optional)</span>
          </label>
          <input
            {...describe("fullName")}
            className="input"
            value={form.fullName}
            onChange={set("fullName")}
            autoComplete="name"
            maxLength={FULL_NAME_MAX_LENGTH}
          />
          {fieldError("fullName")}
        </div>

        <div className="field">
          <label htmlFor={FIELD_IDS.password} className="label">
            Password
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
            Confirm password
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
          {busy ? "Creating account…" : "Create account"}
        </button>
      </form>

      <p className="auth-switch">
        Already have an account?{" "}
        <Link to={paths.login()} state={location.state}>
          Log in
        </Link>
      </p>
    </div>
  );
}
