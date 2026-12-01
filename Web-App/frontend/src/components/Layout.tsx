import type { ReactNode } from "react";
import { Link, useLocation } from "react-router-dom";
import { useAuth } from "../auth/authStore";
import { useChat } from "../chat/chatStore";
import { config } from "../config";
import { paths, type ReturnState } from "../routes";
import { ChatPanel } from "./chat/ChatPanel";
import { ChatToggle } from "./chat/ChatToggle";
import "./export/export.css";

function AccountArea() {
  const { user, logout } = useAuth();
  const location = useLocation();
  if (user) {
    return (
      <span className="user-menu">
        <span className="user-name">
          Signed in as <b>{user.full_name || user.username}</b>
        </span>
        <Link to={paths.history()} className="btn small secondary">
          History
        </Link>
        <Link to={paths.watchlist()} className="btn small secondary">
          Watchlist
        </Link>
        <button type="button" className="btn small secondary" onClick={logout}>
          Log out
        </button>
      </span>
    );
  }
  const onAuthPage = location.pathname === paths.login() || location.pathname === paths.register();
  if (onAuthPage) return null;
  const state: ReturnState = { from: `${location.pathname}${location.search}` };
  return (
    <Link to={paths.login()} state={state} className="btn small secondary">
      Log in
    </Link>
  );
}

export function Layout({ children }: { children: ReactNode }) {
  const { open } = useChat();
  return (
    <div className={open ? "app chat-open" : "app"}>
      <a className="skip-link" href="#main">
        Skip to content
      </a>
      <header className="site-header">
        <Link to={paths.search()} className="brand">
          Vigil MD
        </Link>
        <Link to={paths.recalls()} className="nav-link">
          Recalls
        </Link>
        {config.useMocks && (
          <span className="mock-badge" title="Answers come from example files, not the API">
            Example data
          </span>
        )}
        <span className="header-spacer" />
        <AccountArea />
        <ChatToggle />
      </header>
      <div className="shell">
        <main id="main" className="site-main">
          {children}
        </main>
        {open && <ChatPanel />}
      </div>
      <footer className="site-footer">
        Vigil MD shows what FDA adverse-event reports and recalls say. It does not give medical advice.
      </footer>
    </div>
  );
}
