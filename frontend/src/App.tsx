// App shell: route table + role-gated rail (Wave 6a A1b; session 138 L-S moved
// the top nav into the left-rail AppShell). Every view is React.lazy-loaded.
// This file PRE-DECLARES the full route table (session 138 plan m-3: L-S owns
// App.tsx) so the page lanes (Ask, Inspector, Browse/Review/Tensions/Admin)
// only ever touch their own view files:
//   /ask, /ask/:traceId, /ask/c/:conversationId (session 141; the conversation page, lever-gated in Ask), /saved, /inspector/:traceId?, /browse, /pages/:id,
//   /entities/:id (an entity without a page), /pages/:id/diff, /review, /tensions, /admin, /my-documents (session 142 lane E-UI, Personal User Stores), /login.
// /login renders outside the shell (no rail before sign-in).
import { Suspense, lazy, useEffect, useState } from "react";
import { Navigate, Outlet, Route, Routes, useLocation } from "react-router-dom";

import { api } from "./api/client";
import type { UserCtx } from "./api/types";
import { ScopeProvider, useScope } from "./components/scope/ScopeContext";
import { AppShell } from "./components/shell/AppShell";

// Named exports throughout this codebase (not default): wrap each dynamic
// import so React.lazy still gets the { default } shape it requires.
const Login = lazy(() => import("./views/Login").then((m) => ({ default: m.Login })));
const Ask = lazy(() => import("./views/Ask").then((m) => ({ default: m.Ask })));
const Saved = lazy(() => import("./views/Saved").then((m) => ({ default: m.Saved })));
const Inspector = lazy(() => import("./views/Inspector").then((m) => ({ default: m.Inspector })));
// Browse / Pages: THREE top-level routes (Wave 6a A3 pinned decision), not
// nested under /browse/*: /browse, /pages/:id, /pages/:id/diff.
const Browse = lazy(() => import("./views/Browse").then((m) => ({ default: m.Browse })));
const PageView = lazy(() =>
  import("./views/pages/PageView").then((m) => ({ default: m.PageView })),
);
const EntityView = lazy(() =>
  import("./views/pages/EntityView").then((m) => ({ default: m.EntityView })),
);
const RevisionDiff = lazy(() =>
  import("./views/pages/RevisionDiff").then((m) => ({ default: m.RevisionDiff })),
);
const Admin = lazy(() => import("./views/Admin").then((m) => ({ default: m.Admin })));
const Review = lazy(() => import("./views/Review").then((m) => ({ default: m.Review })));
const Tensions = lazy(() => import("./views/Tensions").then((m) => ({ default: m.Tensions })));
const MyDocuments = lazy(() =>
  import("./views/MyDocuments").then((m) => ({ default: m.MyDocuments })),
);

function RouteFallback() {
  return <p className="routeLoading">Loading…</p>;
}

export default function App() {
  const [user, setUser] = useState<UserCtx | null>(null);
  // PUS: whether the session user is known yet (the scope provider waits for it before applying a remembered scope).
  const [userKnown, setUserKnown] = useState(false);
  const location = useLocation();

  // Role-gated rail: fetch the session user; refetch on navigation so the rail
  // updates after login/logout. 401 here is a normal outcome (login page):
  // never redirect from the nav probe.
  useEffect(() => {
    let cancelled = false;
    api<UserCtx>("/auth/me", { redirectOn401: false })
      .then((u) => {
        if (cancelled) return;
        setUser(u);
        setUserKnown(true);
      })
      .catch(() => {
        if (cancelled) return;
        setUser(null);
        setUserKnown(true);
      });
    return () => {
      cancelled = true;
    };
  }, [location.pathname]);

  return (
    <ScopeProvider userId={userKnown ? (user?.user_id ?? null) : undefined}>
      <AppRoutes user={user} />
    </ScopeProvider>
  );
}

function AppRoutes({ user }: { user: UserCtx | null }) {
  const { scope, ready } = useScope();
  // PUS (session 142 lane E-UI, IMPLEMENTATION-PLAN section 9): in scope `mine` the store's OWNER decides its
  // review items, tensions and splits, whatever the corpus roles say (km.api.deps.require_scope_reviewer /
  // require_scope_admin), so the Review and Tensions views are his there; the Admin view stays corpus-admin only.
  const mine = scope === "mine";

  // Global constraint 11 (two-role model): require_reviewer = admin OR
  // can_adjudicate. The Tensions dashboard is reviewer-gated (adjudication is
  // the grantable surface). Per the **M9 amendment** (Wave 6b Task 1H,
  // addendum D-IMPL-66, superseding D-IMPL-60's admin-only fence), page_diff
  // publish/keep + topic-touch are ALSO reviewer-grantable, so the Review link
  // is reviewer-gated too: Review.tsx's `isAdmin` prop scopes a non-admin
  // reviewer to the page_diff-only view (GET /admin/review still 403s them for
  // the four claim-layer kinds, and Review.tsx never renders those tabs for a
  // non-admin). `/admin` (user management, thresholds, etc.) stays admin-only:
  // least privilege, only page_diff review was delegated.
  const isReviewer =
    user?.role === "admin" || user?.can_adjudicate === true || (mine && user !== null);
  const isAdmin = user?.role === "admin";

  // A scope switch remounts the shell and the view, so every read (the rail's conversation lists included) is made
  // again with the new scope header. While a remembered `mine` waits for the store read, nothing of the shell is
  // mounted: no read goes out in the wrong scope.
  const shell = ready ? (
    <AppShell key={scope} user={user} isReviewer={isReviewer} isAdmin={isAdmin}>
      <Suspense fallback={<RouteFallback />}>
        <Outlet />
      </Suspense>
    </AppShell>
  ) : (
    <RouteFallback />
  );

  return (
    <Routes>
      <Route
        path="/login"
        element={
          <Suspense fallback={<RouteFallback />}>
            <Login />
          </Suspense>
        }
      />
      <Route element={shell}>
        <Route path="/" element={<Navigate to="/ask" replace />} />
        <Route path="/ask" element={<Ask />} />
        <Route path="/ask/:traceId" element={<Ask />} />
        <Route path="/ask/c/:conversationId" element={<Ask />} />
        <Route path="/saved" element={<Saved />} />
        <Route path="/inspector/:traceId?" element={<Inspector />} />
        <Route path="/browse" element={<Browse />} />
        <Route path="/pages/:id" element={<PageView />} />
        <Route path="/pages/:id/diff" element={<RevisionDiff />} />
        <Route path="/entities/:id" element={<EntityView />} />
        <Route path="/admin" element={<Admin />} />
        <Route path="/review" element={<Review isAdmin={isAdmin || (mine && user !== null)} />} />
        <Route path="/tensions" element={<Tensions />} />
        <Route path="/my-documents" element={<MyDocuments />} />
        <Route path="*" element={<Navigate to="/ask" replace />} />
      </Route>
    </Routes>
  );
}
