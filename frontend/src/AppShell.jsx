import { useEffect, useState } from "react";
import { NavLink, Outlet, useLocation } from "react-router";

import Disclosure from "./components/Disclosure.jsx";
import ErrorNotice from "./components/ErrorNotice.jsx";
import Skeleton from "./components/Skeleton.jsx";
import WakingNotice from "./components/WakingNotice.jsx";
import { customerLabel, formatMoney } from "./format.js";
import { useUser } from "./UserContext.jsx";
import "./AppShell.css";

const NAV = [
  { to: "/", label: "Home", end: true },
  { to: "/dashboard", label: "Dashboard" },
  { to: "/transactions", label: "Transactions" },
  { to: "/analyze", label: "Analyze" },
  { to: "/screen", label: "Screen" },
  { to: "/ask", label: "Ask" },
];

const NARROW = "(max-width: 720px)";

function useNarrow() {
  const [narrow, setNarrow] = useState(() => typeof window !== "undefined" && window.matchMedia?.(NARROW).matches);
  useEffect(() => {
    const query = window.matchMedia?.(NARROW);
    if (!query) return undefined;
    const update = () => setNarrow(query.matches);
    query.addEventListener("change", update);
    return () => query.removeEventListener("change", update);
  }, []);
  return Boolean(narrow);
}

const THEME_KEY = "finshield-theme";

/** Light by default; "night" (night watch) only when the reader chose it. */
function useTheme() {
  const [theme, setTheme] = useState(() => {
    try {
      return window.localStorage.getItem(THEME_KEY) === "night" ? "night" : "light";
    } catch {
      return "light";
    }
  });
  useEffect(() => {
    document.documentElement.dataset.theme = theme;
    try {
      window.localStorage.setItem(THEME_KEY, theme);
    } catch {
      // Private windows may refuse storage; the choice then lasts this visit.
    }
  }, [theme]);
  return [theme, setTheme];
}

export default function AppShell() {
  const narrow = useNarrow();
  const [theme, setTheme] = useTheme();
  const themeToggle = (
    <button
      type="button"
      className="topbar-theme"
      aria-pressed={theme === "night"}
      aria-label="Night watch"
      onClick={() => setTheme(theme === "night" ? "light" : "night")}
    >
      Night watch: {theme === "night" ? "on" : "off"}
    </button>
  );
  const [menuOpen, setMenuOpen] = useState(false);
  const location = useLocation();
  // A followed link closes the menu.
  useEffect(() => setMenuOpen(false), [location.pathname]);

  const links = (
    <ul className="topbar-nav">
      {NAV.map(({ to, label, end }) => (
        <li key={to}>
          <NavLink to={to} end={end} className="topbar-link">
            {label}
          </NavLink>
        </li>
      ))}
    </ul>
  );

  return (
    <div className="shell">
      <a className="skip-link" href="#main">
        Skip to content
      </a>
      <header className="topbar">
        <div className="topbar-inner">
          <NavLink to="/" className="topbar-brand">
            FinShield
          </NavLink>
          {narrow ? (
            <button
              type="button"
              className="button-secondary topbar-menu"
              aria-expanded={menuOpen}
              aria-controls="main-menu"
              onClick={() => setMenuOpen((open) => !open)}
            >
              {menuOpen ? "Close menu" : "Menu"}
            </button>
          ) : (
            <nav aria-label="Main">{links}</nav>
          )}
          {!narrow && themeToggle}
        </div>
        {narrow && (
          <div className="expand" data-open={menuOpen}>
            <nav id="main-menu" aria-label="Main" inert={!menuOpen || undefined}>
              {links}
              <div className="topbar-menu-theme">{themeToggle}</div>
            </nav>
          </div>
        )}
      </header>
      <CustomerStrip narrow={narrow} />
      <main id="main" className="shell-main" tabIndex={-1}>
        <WakingNotice />
        <Outlet />
      </main>
    </div>
  );
}

function CustomerStrip({ narrow }) {
  const { users, status, error, retry, selectedUser, selectUser } = useUser();

  let body;
  if (status === "error") {
    body = <ErrorNotice compact error={error} subject="Customers" onRetry={retry} />;
  } else if (status === "ready" && users.length === 0) {
    body = <p>No demo customers are available, so transactions cannot be analyzed.</p>;
  } else if (status === "loading" || selectedUser === null) {
    body = (
      <div className="customer-skeleton" aria-busy="true" aria-label="Loading customers">
        <Skeleton width="12rem" height="var(--tap)" />
        <Skeleton width="20rem" />
      </div>
    );
  } else {
    const fields = (
      <dl className="customer-fields">
        <div>
          <dt>Home</dt>
          <dd>
            {selectedUser.home_city}, {selectedUser.home_state}
          </dd>
        </div>
        <div>
          <dt>Average transaction</dt>
          <dd>{formatMoney(selectedUser.average_amount)}</dd>
        </div>
        <div>
          <dt>Usual hours</dt>
          <dd>{selectedUser.active_hours}</dd>
        </div>
        <div>
          <dt>Usual categories</dt>
          <dd>{selectedUser.typical_categories.join(", ")}</dd>
        </div>
        <div>
          <dt>Transactions</dt>
          <dd>{selectedUser.transaction_count.toLocaleString("en-US")}</dd>
        </div>
      </dl>
    );
    body = (
      <>
        <div className="customer-picker">
          <label className="customer-label" htmlFor="customer-select">
            Demo customer
          </label>
          <select
            id="customer-select"
            className="control-select customer-select"
            value={selectedUser.user_id}
            onChange={(event) => selectUser(event.target.value)}
          >
            {users.map((user) => (
              <option key={user.user_id} value={user.user_id}>
                {customerLabel(user.user_id)}
              </option>
            ))}
          </select>
        </div>
        {narrow ? <Disclosure summary="Customer profile">{fields}</Disclosure> : fields}
      </>
    );
  }

  return (
    <section className="customer-strip" aria-label="Demo customer">
      <div className="customer-inner">{body}</div>
    </section>
  );
}
