import { useState } from "react";
import { Link, useSearchParams } from "react-router-dom";
import { api } from "../api/client";
import { failureMessage } from "../api/errors";
import { paths } from "../routes";

const TEXT = {
  confirm: {
    title: "Confirm your weekly e-mail",
    button: "Confirm",
    done: "Thanks: your weekly e-mail is on. It arrives on Wednesdays.",
  },
  unsubscribe: {
    title: "Stop the weekly e-mail",
    button: "Stop the e-mails",
    done: "Done: no more weekly e-mails. Your watchlist is kept; you can add an address again at any time.",
  },
};

/**
 * Where the links in our e-mails lead. The token is sent only when the button is pressed: mail
 * scanners open links in e-mails on their own, and that alone must not confirm or unsubscribe.
 */
export function WatchlistLinkPage({ action }: { action: "confirm" | "unsubscribe" }) {
  const [params] = useSearchParams();
  const token = params.get("token") ?? "";
  const [state, setState] = useState<{ status: "idle" | "busy" | "done" } | { status: "error"; message: string }>({
    status: "idle",
  });
  const text = TEXT[action];

  const go = async () => {
    setState({ status: "busy" });
    try {
      await (action === "confirm" ? api.confirmWatchlistEmail(token) : api.unsubscribeWatchlist(token));
      setState({ status: "done" });
    } catch (e) {
      setState({ status: "error", message: failureMessage(e) });
    }
  };

  return (
    <div className="page">
      <h1>{text.title}</h1>
      {state.status === "done" ? (
        <p className="notice" role="status">
          {text.done} <Link to={paths.watchlist()}>Your watchlist</Link>
        </p>
      ) : !token ? (
        <p className="notice" role="alert">
          This link is incomplete. Please open the link from the e-mail again.
        </p>
      ) : (
        <>
          {state.status === "error" && (
            <p className="notice" role="alert">
              {state.message}
            </p>
          )}
          <button type="button" className="btn" disabled={state.status === "busy"} onClick={go}>
            {text.button}
          </button>
        </>
      )}
    </div>
  );
}
