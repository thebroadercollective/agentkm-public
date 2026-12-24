import { useEffect, useState } from "react";
import { NavLink, Route, Routes, useLocation, useNavigate } from "react-router-dom";

import { api, mockEnabled, UNAUTHORIZED_EVENT } from "./api/client";
import { Badge, EmptyState, Icon, Spinner, ThemeToggle } from "./components/ui";
import type { IconName } from "./components/ui";
import { useLoad } from "./lib/hooks";
import { RegistryProvider } from "./lib/registry";
import { ComparePage } from "./views/Compare";
import { Login } from "./views/Login";
import { NewEvaluation } from "./views/NewEvaluation";
import { PacksPage } from "./views/Packs";
import { ResultsPage } from "./views/Results";
import { RunLive } from "./views/RunLive";
import { RunsPage } from "./views/Runs";

const NAV: { to: string; label: string; icon: IconName; end?: boolean }[] = [
  { to: "/", label: "Runs", icon: "runs", end: true },
  { to: "/new", label: "New evaluation", icon: "plus" },
  { to: "/packs", label: "Packs", icon: "pack" },
];

function Shell({ children }: { children: React.ReactNode }) {
  const mock = mockEnabled();
  return (
    <div className="shell">
      <a className="skip" href="#main">
        Skip to content
      </a>
      <header className="topbar">
        <div className="topbar-inner">
          <NavLink to="/" className="brand" aria-label="kmeval home">
            <svg width="22" height="22" viewBox="0 0 22 22" aria-hidden="true" className="brand-mark">
              <rect x="1" y="1" width="20" height="20" rx="5" fill="none" stroke="currentColor" strokeWidth="1.5" />
              <path d="M5 15h3V9H5zM9.5 15h3V5.5h-3zM14 15h3v-4h-3z" fill="currentColor" />
            </svg>
            <span className="brand-name">kmeval</span>
            <span className="brand-sub">model evaluation for AgentKM</span>
          </NavLink>
          <nav className="nav" aria-label="Main">
            {NAV.map((n) => (
              <NavLink key={n.to} to={n.to} end={n.end} className={({ isActive }) => (isActive ? "nav-link active" : "nav-link")}>
                <Icon name={n.icon} size={16} />
                <span>{n.label}</span>
              </NavLink>
            ))}
          </nav>
          <div className="topbar-tools">
            {mock && (
              <Badge tone="warn" title="Every screen shows invented fixture data; nothing is sent to a server.">
                Mock data
              </Badge>
            )}
            <ThemeToggle />
          </div>
        </div>
      </header>
      <main id="main" className="main" tabIndex={-1}>
        {children}
      </main>
    </div>
  );
}

export function App() {
  const navigate = useNavigate();
  const location = useLocation();
  const [authTick, setAuthTick] = useState(0);
  const reg = useLoad(() => api.registry(), [authTick]);

  useEffect(() => {
    const on = () => {
      if (location.pathname !== "/login") navigate(`/login?next=${encodeURIComponent(location.pathname + location.search)}`);
    };
    window.addEventListener(UNAUTHORIZED_EVENT, on);
    return () => window.removeEventListener(UNAUTHORIZED_EVENT, on);
  }, [navigate, location]);

  if (location.pathname === "/login") {
    return (
      <Shell>
        <Login onLoggedIn={() => setAuthTick((t) => t + 1)} />
      </Shell>
    );
  }

  if (!reg.data) {
    return (
      <Shell>
        {reg.error ? (
          <EmptyState
            tone="error"
            title="kmeval could not load its metric registry"
            description={`${reg.error} Check that the kmeval API is running, then try again.`}
            action={{ label: "Try again", onClick: reg.reload }}
          />
        ) : (
          <div className="loading">
            <Spinner /> Loading
          </div>
        )}
      </Shell>
    );
  }

  return (
    <RegistryProvider value={reg.data}>
      <Shell>
        <Routes>
          <Route path="/" element={<RunsPage />} />
          <Route path="/new" element={<NewEvaluation />} />
          <Route path="/runs/:id/live" element={<RunLive />} />
          <Route path="/runs/:id" element={<ResultsPage />} />
          <Route path="/compare" element={<ComparePage />} />
          <Route path="/packs" element={<PacksPage />} />
          <Route
            path="*"
            element={<EmptyState title="This page does not exist" description="Use the menu above to go to Runs, New evaluation or Packs." />}
          />
        </Routes>
      </Shell>
    </RegistryProvider>
  );
}
