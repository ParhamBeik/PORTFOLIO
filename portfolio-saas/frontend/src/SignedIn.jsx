import { lazy, Suspense } from "react";
import { Navigate, Outlet, Route, Routes, useLocation } from "react-router-dom";
import Legal from "./components/Legal.jsx";
import { PortfolioProvider, usePortfolio } from "./components/PortfolioContext.jsx";
import ResetPassword from "./components/ResetPassword.jsx";
import Shell from "./components/Shell.jsx";
import { Loading } from "./components/ui.jsx";
import VerifyEmail from "./components/VerifyEmail.jsx";
import { hasAnyHoldings } from "./holdingsGate.js";

// Everything behind the sign-in. Its own chunk, so a stranger reading the
// public page does not download the app.
const Onboarding = lazy(() => import("./pages/Onboarding.jsx"));
const Alerts = lazy(() => import("./pages/Alerts.jsx"));
const Ops = lazy(() => import("./pages/Ops.jsx"));
const PortfolioDestination = lazy(() => import("./pages/Consolidated.jsx").then((m) => ({ default: m.PortfolioDestination })));
const ActivityDestination = lazy(() => import("./pages/Consolidated.jsx").then((m) => ({ default: m.ActivityDestination })));
const ResearchDestination = lazy(() => import("./pages/Consolidated.jsx").then((m) => ({ default: m.ResearchDestination })));
const CompareDestination = lazy(() => import("./pages/Consolidated.jsx").then((m) => ({ default: m.CompareDestination })));

function MarketsRedirect() {
  const { search } = useLocation();
  const view = new URLSearchParams(search).get("view");
  return <Navigate to={view === "comparison" ? "/compare" : "/research?view=companies"} replace />;
}

function LegacyRedirect({ to }) {
  const { search, hash } = useLocation();
  const [path, targetQuery = ""] = to.split("?");
  const params = new URLSearchParams(search);
  for (const [key, value] of new URLSearchParams(targetQuery)) params.set(key, value);
  const query = params.toString();
  return <Navigate to={`${path}${query ? `?${query}` : ""}${hash}`} replace />;
}

export default function SignedIn({ user, onLogout, onUserChange }) {
  return (
    <PortfolioProvider key={user.id} enabled>
      <Suspense fallback={<Loading testId="route-loading" />}>
        <Routes>
          <Route path="/reset-password" element={<ResetPassword />} />
          <Route path="/verify-email" element={<VerifyEmail />} />
          {/* A signed-in visitor has no business on the auth card -- and one
              lands here whenever sign-in did not rewrite the URL. */}
          <Route path="/login" element={<Navigate to="/" replace />} />
          <Route path="/signup" element={<Navigate to="/" replace />} />
          <Route
            element={
              <Shell
                user={user}
                onLogout={onLogout}
                onUserChange={onUserChange}
              />
            }
          >
            {/* Inside the shell: these are reached from the footer of every
                page, and rendering them outside it dropped a signed-in reader
                onto a bare page whose only way out said "Back to sign in". */}
            <Route path="/privacy" element={<Legal kind="privacy" authed />} />
            <Route path="/terms" element={<Legal kind="terms" authed />} />
            {/* Outside the gate: a watched company needs no holding. The example
                portfolio belongs to nobody, so it has no alerts. */}
            {!user.is_demo && <Route path="/alerts" element={<Alerts />} />}
            <Route element={<HoldingsGate user={user} />}>
              <Route index element={<PortfolioDestination user={user} />} />
              <Route path="/activity" element={<ActivityDestination />} />
              <Route path="/research" element={<ResearchDestination />} />
              <Route path="/explore" element={<LegacyRedirect to="/research?view=companies" />} />
              <Route path="/compare" element={<CompareDestination />} />
              <Route path="/risk" element={<LegacyRedirect to="/compare" />} />
              <Route path="/markets" element={<MarketsRedirect />} />
              <Route path="/guidance" element={<LegacyRedirect to="/compare" />} />
              <Route path="/optimal" element={<LegacyRedirect to="/compare" />} />
              <Route path="/universe" element={<LegacyRedirect to="/compare" />} />
              <Route path="/best-overall" element={<LegacyRedirect to="/compare" />} />
              <Route path="/onboarding" element={<Onboarding />} />
              <Route path="/ledger" element={<LegacyRedirect to="/activity" />} />
              <Route path="/family" element={<LegacyRedirect to="/?view=breakdown" />} />
              <Route path="/breakdown" element={<LegacyRedirect to="/?view=breakdown" />} />
              <Route path="/comparison" element={<LegacyRedirect to="/compare" />} />
              <Route path="/prices" element={<LegacyRedirect to="/research?view=companies" />} />
              <Route path="/ops" element={<Ops user={user} />} />
              <Route path="*" element={<Navigate to="/" replace />} />
            </Route>
          </Route>
        </Routes>
      </Suspense>
    </PortfolioProvider>
  );
}

// One gate for both directions: empty accounts belong on onboarding, and an
// account that already has holdings should not sit on "Add your first holding"
// because they bookmarked the URL or signed in from a deep link. The old guard
// lived only on `/`, so signing in at `/ledger` skipped onboarding entirely.
function HoldingsGate({ user }) {
  const { pathname } = useLocation();
  const { accounts, loading, error } = usePortfolio();
  const onOnboarding = pathname === "/onboarding";
  const exempt = pathname === "/ops" && user?.role === "admin";

  if (loading || exempt) return <Outlet />;

  const hasHoldings = hasAnyHoldings(accounts);

  if (!error) {
    if (!hasHoldings && !onOnboarding) {
      return <Navigate to="/onboarding" replace />;
    }
    if (hasHoldings && onOnboarding) {
      return <Navigate to="/" replace />;
    }
  }

  return <Outlet />;
}
