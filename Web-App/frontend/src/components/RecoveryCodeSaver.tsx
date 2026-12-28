import { useEffect, useRef, useState } from "react";
import { saveBlob } from "../api/export";

interface Props {
  /** The code exactly as the API sent it (e.g. 7KQ2-M9XD-4TRP-WB6H). */
  code: string;
  username: string;
  /** "h1" when it is the page's main content (sign-up, reset), "h2" inside a page section. */
  heading: "h1" | "h2" | "h3";
  /** One line above the instructions, e.g. "Your password has been changed." */
  intro?: string;
  /** The button that leaves this screen; enabled once the user ticks "I have saved…". */
  doneLabel: string;
  onDone: () => void;
}

/**
 * Shows a recovery code once, with what it is for and how to keep it. The code is kept in
 * memory only (never in the browser's storage); "Download" makes a text file the user saves
 * themselves. The button that leaves is off until the user says they saved it.
 */
export function RecoveryCodeSaver({ code, username, heading: Heading, intro, doneLabel, onDone }: Props) {
  const [saved, setSaved] = useState(false);
  const [copyState, setCopyState] = useState<"idle" | "copied" | "failed">("idle");
  const headingRef = useRef<HTMLHeadingElement>(null);

  // Move focus here, so screen readers start with the heading of the new screen.
  useEffect(() => headingRef.current?.focus(), []);

  const copy = async () => {
    try {
      await navigator.clipboard.writeText(code);
      setCopyState("copied");
    } catch {
      setCopyState("failed");
    }
  };

  const download = () => {
    const text = [
      "Vigil MD recovery code",
      "",
      `Username: ${username}`,
      `Recovery code: ${code}`,
      `Made on: ${new Date().toISOString().slice(0, 10)}`,
      "",
      "If you forget your password, choose \"Forgot password?\" on the log-in page and enter",
      "your username, this code and a new password. Each code works once: after using it you",
      "get a new one. Keep this file somewhere only you can open.",
      "",
    ].join("\n");
    saveBlob(new Blob([text], { type: "text/plain;charset=utf-8" }), "vigil-md-recovery-code.txt");
  };

  return (
    <section className="recovery-code" aria-labelledby="recovery-code-heading">
      <Heading id="recovery-code-heading" ref={headingRef} tabIndex={-1}>
        Save your recovery code
      </Heading>
      {intro && <p>{intro}</p>}
      <p>
        If you forget your password, this code is the only way back into your account. We don't have your e-mail
        address, so we can't send you a reset link.
      </p>

      <p className="recovery-code-value" aria-label="Your recovery code">
        <code>{code}</code>
      </p>
      <div className="recovery-code-actions">
        <button type="button" className="btn secondary" onClick={copy}>
          Copy
        </button>{" "}
        <button type="button" className="btn secondary" onClick={download}>
          Download as a text file
        </button>
        <span role="status" className="hint">
          {copyState === "copied" && " Copied."}
          {copyState === "failed" && " Couldn't copy. Select the code and copy it yourself."}
        </span>
      </div>

      <ul className="recovery-code-rules">
        <li>Save it in a password manager, write it down, or keep the file somewhere only you can open.</li>
        <li>We show it only now. We keep a scrambled copy, so we can't show it to you again.</li>
        <li>Each code works once. When you use it, you'll get a new one to save.</li>
        <li>
          Lost it? While you're logged in, you can make a new one on the History page under <strong>Account</strong>.
        </li>
      </ul>

      <label className="checkbox">
        <input type="checkbox" checked={saved} onChange={(e) => setSaved(e.target.checked)} />
        I have saved my recovery code
      </label>
      <button type="button" className="btn" disabled={!saved} onClick={onDone}>
        {doneLabel}
      </button>
    </section>
  );
}
