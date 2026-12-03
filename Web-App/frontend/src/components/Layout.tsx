import { useState, type ReactNode } from "react";
import { Link, NavLink, useLocation } from "react-router-dom";
import { useAuth } from "../auth/authStore";
import { useChat } from "../chat/chatStore";
import { config } from "../config";
import { paths, type ReturnState } from "../routes";
import { ChatPanel } from "./chat/ChatPanel";
import { ChatToggle } from "./chat/ChatToggle";
import { Icon, type IconName } from "./icons";
import { ThemeToggle } from "./ThemeToggle";
import "./export/export.css";

/** "Good morning" etc. by the visitor's clock; with their name when logged in. */
function greeting(name?: string | null, hour = new Date().getHours()): string {
  const part = hour < 12 ? "Good morning" : hour < 18 ? "Good afternoon" : "Good evening";
  return name ? `${part}, ${name}` : part;
}

function initials(name: string): string {
  const parts = name.trim().split(/\s+/).filter(Boolean);
  const first = parts[0] ?? "";
  const last = parts.length > 1 ? (parts[parts.length - 1] ?? "") : "";
  return (last ? `${first.charAt(0)}${last.charAt(0)}` : first.slice(0, 2)).toUpperCase();
}

function NavItem({ to, icon, children, end }: { to: string; icon: IconName; children: ReactNode; end?: boolean }) {
  return (
    <li>
      <NavLink to={to} end={end} className={({ isActive }) => (isActive ? "side-link active" : "side-link")}>
        <Icon name={icon} />
        <span>{children}</span>
      </NavLink>
    </li>
  );
}

/** Bottom of the sidebar: who is logged in and "Log out", or "Log in". */
function AccountArea() {
  const { user, logout } = useAuth();
  const location = useLocation();
  if (user) {
    const name = user.full_name || user.username;
    return (
      <div className="user-card">
        <span className="avatar" aria-hidden="true">
          {initials(name)}
        </span>
        <span className="user-name">
          Signed in as <b>{name}</b>
        </span>
        <button type="button" className="icon-btn ghost" onClick={logout} title="Log out">
          <Icon name="logout" />
          <span className="visually-hidden">Log out</span>
        </button>
      </div>
    );
  }
  const onAuthPage = location.pathname === paths.login() || location.pathname === paths.register();
  if (onAuthPage) return null;
  const state: ReturnState = { from: `${location.pathname}${location.search}` };
  return (
    <div className="login-card">
      <p className="login-card-title">Save your questions</p>
      <p className="login-card-text">Log in to keep your history and a watchlist of devices.</p>
      <Link to={paths.login()} state={state} className="btn block">
        Log in
      </Link>
    </div>
  );
}

export function Layout({ children }: { children: ReactNode }) {
  const { open } = useChat();
  const { user } = useAuth();
  const location = useLocation();
  // The phone menu is open for the page it was opened on: going to another page closes it.
  const [navOpenOn, setNavOpenOn] = useState<string | null>(null);
  const navOpen = navOpenOn === location.pathname;
  const setNavOpen = (open: boolean) => setNavOpenOn(open ? location.pathname : null);

  const classes = ["app", open && "chat-open", navOpen && "nav-open"].filter(Boolean).join(" ");

  return (
    <div className={classes}>
      <a className="skip-link" href="#main">
        Skip to content
      </a>
      <aside className="sidebar" id="sidebar" aria-label="Site">
        <div className="sidebar-top">
          <Link to={paths.search()} className="brand">
            <span className="brand-mark" aria-hidden="true">
              V
            </span>
            Vigil MD
          </Link>
          <button type="button" className="icon-btn ghost nav-close" onClick={() => setNavOpen(false)}>
            <Icon name="close" />
            <span className="visually-hidden">Close menu</span>
          </button>
        </div>
        <nav aria-label="Main">
          <p className="side-heading">Explore</p>
          <ul className="side-nav">
            <NavItem to={paths.search()} icon="search" end>
              Search
            </NavItem>
            <NavItem to={paths.recalls()} icon="recall">
              Recalls
            </NavItem>
          </ul>
          {user && (
            <>
              <p className="side-heading">Your account</p>
              <ul className="side-nav">
                <NavItem to={paths.history()} icon="history">
                  History
                </NavItem>
                <NavItem to={paths.watchlist()} icon="watch">
                  Watchlist
                </NavItem>
              </ul>
            </>
          )}
        </nav>
        <div className="sidebar-bottom">
          <AccountArea />
        </div>
      </aside>
      {navOpen && <div className="nav-scrim" onClick={() => setNavOpen(false)} aria-hidden="true" />}

      <div className="workspace">
        <header className="topbar">
          <button
            type="button"
            className="icon-btn ghost nav-toggle"
            aria-expanded={navOpen}
            aria-controls="sidebar"
            onClick={() => setNavOpen(true)}
          >
            <Icon name="menu" />
            <span className="visually-hidden">Menu</span>
          </button>
          <p className="greeting">{greeting(user ? user.full_name || user.username : null)}</p>
          {config.useMocks && (
            <span className="mock-badge" title="Answers come from example files, not the API">
              Example data
            </span>
          )}
          <span className="header-spacer" />
          <ThemeToggle />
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
    </div>
  );
}
