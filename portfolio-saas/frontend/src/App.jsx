import { languageReady, translate, useT } from "./i18n.js";
import { lazy, Suspense, useEffect, useState } from "react";
import { BrowserRouter, Navigate, Route, Routes, useLocation } from "react-router-dom";
import { auth, closeDemo, isDemo, mayHaveSession, me, openDemo, restoreSession, SESSION_EXPIRED_EVENT } from "./api.js";
import { clearMobileData, hasOfflineSnapshot, isNative } from "./mobile.js";
import { beginPage } from "./perf.js";
import { countDemo, countVisit } from "./usage.js";
import { Network } from "@capacitor/network";
import { setErrorUser } from "./errorReporting.js";
import { Loading } from "./components/ui.jsx";
import Landing from "./pages/Landing.jsx";

// Only the public page is in the first download. Every other page is fetched
// when it is opened, together with the Persian it needs.
const page = (load) => lazy(() => Promise.all([load(), languageReady()]).then(([m]) => m));
const loadSignedIn = () => import("./SignedIn.jsx");
const SignedIn = page(loadSignedIn);
const OfflinePortfolio = page(() => import("./OfflinePortfolio.jsx"));
const Auth = page(() => import("./components/Auth.jsx"));
const ResetPassword = page(() => import("./components/ResetPassword.jsx"));
const VerifyEmail = page(() => import("./components/VerifyEmail.jsx"));
const Legal = page(() => import("./components/Legal.jsx"));

const PAGE_TITLES = {
  "/": "Portfolio",
  "/activity": "Activity",
  "/alerts": "Alerts",
  "/research": "Research",
  "/compare": "Compare",
  "/ledger": "Ledger",
  "/family": "Breakdown",
  "/breakdown": "Breakdown",
  "/comparison": "Comparison",
  "/ops": "Operations",
  "/onboarding": "Onboarding",
  "/privacy": "Privacy",
  "/terms": "Terms",
  "/reset-password": "Reset password",
  "/verify-email": "Confirm your email",
  "/login": "Sign in",
  "/signup": "Create account",
};

// Where to send someone after they sign in. Only a same-origin absolute path is
// accepted: `next` arrives in a URL anyone can hand out, so `//evil.com` (a
// protocol-relative URL) and a backslash variant (browsers normalise `\` to `/`)
// are open-redirect payloads, not paths. Anything else falls back to the root.
function safeNext(search) {
  const raw = new URLSearchParams(search).get("next");
  if (!raw || !raw.startsWith("/") || raw.startsWith("//") || raw.includes("\\")) {
    return "/";
  }
  return raw;
}

// The signed-out catch-all. Sends an unauthenticated deep link to /login while
// remembering where it was going, so a shared link to /ledger survives the
// detour instead of silently becoming "/".
function LoginRedirect() {
  const { pathname, search, hash } = useLocation();
  const attempted = `${pathname}${search}${hash}`;
  return (
    <Navigate
      replace
      to={
        pathname === "/"
          ? "/login"
          : `/login?next=${encodeURIComponent(attempted)}`
      }
    />
  );
}

// Signing in swaps one BrowserRouter for another, and the new one reads whatever
// URL the address bar holds -- which is still /login. Rewriting the URL before
// the state change is what makes the signed-in tree mount on the requested page;
// `HoldingsGate` still overrides it for an account with no holdings, which is the
// intended first-run path.
function AuthRoute({ mode, onAuthed }) {
  const { search } = useLocation();
  return (
    <Auth
      initialMode={mode}
      onAuthed={(profile) => {
        const next = safeNext(search);
        if (next !== "/login") window.history.replaceState(null, "", next);
        onAuthed(profile);
      }}
    />
  );
}

function RouteTitle({ signedIn = false }) {
  const t = useT();
  const { pathname, search } = useLocation();
  const view = new URLSearchParams(search).get("view");
  // "/" is two pages. Timed under one name, the public page's quick loads would
  // hide a slow portfolio.
  const publicPage = pathname === "/" && !signedIn;

  useEffect(() => {
    beginPage(publicPage ? "/welcome" : view ? `${pathname}:${view}` : pathname);
  }, [pathname, view, publicPage]);

  const name = publicPage
    ? "Track what you own in Iran's markets"
    : PAGE_TITLES[pathname] || (signedIn ? "Portfolio" : "Sign in");
  const title = `${t(name)} — Holdings`;
  useEffect(() => { document.title = title; }, [title]);

  return null;
}

export default function App() {
  const [user, setUser] = useState(null);
  // A browser that never signed in has nothing to restore, so the public page is
  // the first thing it draws. Any other waits to learn whether it is a member.
  const [ready, setReady] = useState(() => !mayHaveSession() && !isDemo());
  const [notice, setNotice] = useState("");
  const [offline, setOffline] = useState(false);
  useEffect(() => { setErrorUser(user?.id); }, [user]);
  const [offlineAvailable, setOfflineAvailable] = useState(false);

  useEffect(() => {
    if (!isNative) return undefined;
    let live = true;
    const onConnection = async (event) => {
      if (event.detail) return;
      const available = await hasOfflineSnapshot().catch(() => false);
      if (!live) return;
      setOfflineAvailable(available);
      setOffline(true);
    };
    window.addEventListener("holdings:network-change", onConnection);
    return () => {
      live = false;
      window.removeEventListener("holdings:network-change", onConnection);
    };
  }, []);

  useEffect(() => {
    countVisit(mayHaveSession());
    if (mayHaveSession() || isDemo()) {
      // Most likely a member: fetch the app while the session is being checked.
      loadSignedIn().catch(() => {});
      languageReady();
    }
    (async () => {
      try {
        if (isDemo()) {
          setUser(await openDemo());
          return;
        }
        // `restoreSession` RESOLVES with null when there is no session rather
        // than throwing, so calling `me()` regardless sent a request that could
        // only 401 -- a second red line in the console of every signed-out
        // visitor. The refresh attempt itself is unavoidable: the cookie is
        // httpOnly, so asking is the only way to find out.
        const token = await restoreSession();
        setUser(token ? await me() : null);
      } catch {
        setUser(null); // Anonymous is a normal state, not an error.
        if (isNative) {
          const connected = await Network.getStatus().then((s) => s.connected).catch(() => true);
          if (!connected) {
            setOfflineAvailable(await hasOfflineSnapshot().catch(() => false));
            setOffline(true);
          }
        }
      } finally {
        setReady(true);
      }
    })();
  }, []);

  useEffect(() => {
    const onExpired = (event) => {
      setUser(null);
      // A stranger had no session to lose: they are simply back on the public page.
      if (event.detail?.demo) window.history.replaceState(null, "", "/");
      else setNotice("Your session expired. Please sign in again.");
    };
    window.addEventListener(SESSION_EXPIRED_EVENT, onExpired);
    return () => window.removeEventListener(SESSION_EXPIRED_EVENT, onExpired);
  }, []);

  if (!ready) return <Loading testId="app-boot" />;

  if (offline) {
    return <Suspense fallback={<Loading testId="app-boot" />}><OfflinePortfolio available={offlineAvailable} onSignOut={async () => {
      auth.logout();
      await clearMobileData();
      setUser(null);
      setOffline(false);
    }} onReconnect={async () => {
      try {
        const token = await restoreSession();
        if (!token) {
          setOffline(false);
          setNotice("Your session expired. Please sign in again.");
          return;
        }
        setUser(await me());
        setOffline(false);
      } catch {
        throw new Error("Still offline. Your saved portfolio remains available.");
      }
    }} /></Suspense>;
  }

  const onAuthed = (profile) => {
    setNotice("");
    setUser(profile);
  };

  if (!user) {
    return (
      <BrowserRouter>
        <RouteTitle />
        {notice && (
          <p role="alert" className="p-3 text-center text-sm text-[var(--c-warn-text)]">
            {translate(notice)}
          </p>
        )}
        <Suspense fallback={<Loading testId="route-loading" />}>
        <Routes>
          {/* Not in the mobile app, which people install to sign in, and not to
              someone whose session just ended: both want the form. */}
          {!isNative && !notice && <Route path="/" element={<Landing onDemo={async () => {
            onAuthed(await openDemo());
            countDemo();
          }} />} />}
          {/* A privacy policy nobody can read without an account is not a
              privacy policy. The signed-out tree was a single catch-all, so
              /privacy and /terms both answered with the sign-in form. */}
          <Route path="/privacy" element={<Legal kind="privacy" />} />
          <Route path="/terms" element={<Legal kind="terms" />} />
          <Route path="/reset-password" element={<ResetPassword />} />
          <Route path="/verify-email" element={<VerifyEmail />} />
          {/* Real routes, not just a catch-all: /signup is a URL you can hand
              someone. */}
          <Route
            path="/login"
            element={<AuthRoute mode="login" onAuthed={onAuthed} />}
          />
          <Route
            path="/signup"
            element={<AuthRoute mode="signup" onAuthed={onAuthed} />}
          />
          <Route path="*" element={<LoginRedirect />} />
        </Routes>
        </Suspense>
      </BrowserRouter>
    );
  }

  return (
    <BrowserRouter>
      <RouteTitle signedIn />
      <Suspense fallback={<Loading testId="app-boot" />}>
        <SignedIn user={user} onLogout={() => {
          if (isDemo()) {
            closeDemo();
            window.history.replaceState(null, "", "/");
          }
          setUser(null);
        }} onUserChange={setUser} />
      </Suspense>
    </BrowserRouter>
  );
}
