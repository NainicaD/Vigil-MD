import { useState, type FormEvent } from "react";
import { failureMessage } from "../api/errors";
import { useAuth } from "../auth/authStore";
import { PASSWORD_HINT, validateNewPassword } from "../auth/validate";
import { NO_RECOVERY_CODE, PASSWORD_CHANGED } from "../auth/privacy";
import { RecoveryCodeSaver } from "./RecoveryCodeSaver";

/** The History page's "Account" section: change the password, make a new recovery code. */
export function AccountSettings() {
  const { user } = useAuth();
  const [newCode, setNewCode] = useState<string | null>(null);

  if (!user) return null;
  return (
    <section aria-labelledby="history-account" className="history-section history-account">
      <h2 id="history-account">Account</h2>
      {newCode ? (
        <RecoveryCodeSaver
          code={newCode}
          username={user.username}
          heading="h3"
          intro="Your old recovery code no longer works: here is your new one."
          doneLabel="Done"
          onDone={() => setNewCode(null)}
        />
      ) : (
        <>
          {user.has_recovery_code === false && (
            <p className="notice" role="status">
              {NO_RECOVERY_CODE}
            </p>
          )}
          <NewCodeForm onCode={setNewCode} />
          <ChangePasswordForm />
        </>
      )}
    </section>
  );
}

function NewCodeForm({ onCode }: { onCode: (code: string) => void }) {
  const { newRecoveryCode } = useAuth();
  const [password, setPassword] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  const submit = async (e: FormEvent) => {
    e.preventDefault();
    if (!password) {
      setError("Enter your password to make a new recovery code.");
      return;
    }
    setBusy(true);
    setError(null);
    try {
      onCode(await newRecoveryCode(password));
    } catch (err) {
      setError(failureMessage(err));
      setBusy(false);
    }
  };

  return (
    <form className="auth-form" onSubmit={submit} aria-label="New recovery code" noValidate>
      <h3>New recovery code</h3>
      <p>
        Lost your recovery code, or used it? Make a new one. The old one stops working. Enter your password to confirm.
      </p>
      <div className="field">
        <label htmlFor="code-password" className="label">
          Password
        </label>
        <input
          id="code-password"
          className="input"
          type="password"
          autoComplete="current-password"
          value={password}
          onChange={(e) => setPassword(e.target.value)}
        />
      </div>
      {error && (
        <p className="notice" role="alert">
          {error}
        </p>
      )}
      <button type="submit" className="btn secondary" disabled={busy}>
        {busy ? "Making a code…" : "Make a new recovery code"}
      </button>
    </form>
  );
}

function ChangePasswordForm() {
  const { changePassword } = useAuth();
  const [current, setCurrent] = useState("");
  const [password, setPassword] = useState("");
  const [confirm, setConfirm] = useState("");
  const [errors, setErrors] = useState<{ current?: string; password?: string; confirm?: string }>({});
  const [error, setError] = useState<string | null>(null);
  const [done, setDone] = useState(false);
  const [busy, setBusy] = useState(false);

  const submit = async (e: FormEvent) => {
    e.preventDefault();
    const found = { ...(current ? {} : { current: "Enter your current password." }), ...validateNewPassword(password, confirm) };
    setErrors(found);
    setError(null);
    setDone(false);
    const first = (["current", "password", "confirm"] as const).find((k) => found[k]);
    if (first) {
      document.getElementById(`change-${first}`)?.focus();
      return;
    }
    setBusy(true);
    try {
      await changePassword(current, password);
      setCurrent("");
      setPassword("");
      setConfirm("");
      setDone(true);
    } catch (err) {
      setError(failureMessage(err));
    } finally {
      setBusy(false);
    }
  };

  const fieldError = (field: "current" | "password" | "confirm") =>
    errors[field] && (
      <p id={`change-${field}-error`} className="field-error">
        {errors[field]}
      </p>
    );
  const invalid = (field: "current" | "password" | "confirm") => ({
    "aria-invalid": errors[field] ? true : undefined,
    "aria-describedby": errors[field] ? `change-${field}-error` : undefined,
  });

  return (
    <form className="auth-form" onSubmit={submit} aria-label="Change password" noValidate>
      <h3>Change password</h3>
      <p>You stay logged in here; any other place you are logged in is logged out.</p>
      <div className="field">
        <label htmlFor="change-current" className="label">
          Current password
        </label>
        <input
          id="change-current"
          className="input"
          type="password"
          autoComplete="current-password"
          value={current}
          onChange={(e) => setCurrent(e.target.value)}
          {...invalid("current")}
        />
        {fieldError("current")}
      </div>
      <div className="field">
        <label htmlFor="change-password" className="label">
          New password
        </label>
        <input
          id="change-password"
          className="input"
          type="password"
          autoComplete="new-password"
          value={password}
          onChange={(e) => setPassword(e.target.value)}
          {...invalid("password")}
        />
        <p className="field-hint">{PASSWORD_HINT}</p>
        {fieldError("password")}
      </div>
      <div className="field">
        <label htmlFor="change-confirm" className="label">
          Confirm new password
        </label>
        <input
          id="change-confirm"
          className="input"
          type="password"
          autoComplete="new-password"
          value={confirm}
          onChange={(e) => setConfirm(e.target.value)}
          {...invalid("confirm")}
        />
        {fieldError("confirm")}
      </div>
      {error && (
        <p className="notice" role="alert">
          {error}
        </p>
      )}
      {done && (
        <p className="notice" role="status">
          {PASSWORD_CHANGED}
        </p>
      )}
      <button type="submit" className="btn secondary" disabled={busy}>
        {busy ? "Changing password…" : "Change password"}
      </button>
    </form>
  );
}
