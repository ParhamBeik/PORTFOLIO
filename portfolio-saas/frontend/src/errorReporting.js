// Sentry, loaded after the page rather than with it: it is no use to the first
// paint, and most visits never raise anything to report.
//
// Errors thrown before it arrives are kept and handed over, because a crash
// during start-up is the one worth hearing about most.
const DSN = import.meta.env.VITE_SENTRY_DSN;
let sentry = null;

export function startErrorReporting() {
  if (!DSN) return;
  const early = [];
  const keep = (event) => early.push(event.error || event.reason);
  window.addEventListener("error", keep);
  window.addEventListener("unhandledrejection", keep);
  sentry = import("./sentry.js").then((s) => {
    s.init({ dsn: DSN, environment: import.meta.env.MODE, sendDefaultPii: false, tracesSampleRate: 0 });
    window.removeEventListener("error", keep);
    window.removeEventListener("unhandledrejection", keep);
    early.filter(Boolean).forEach((error) => s.captureException(error));
    return s;
  }).catch(() => null); // blocked or offline: the app runs without it
}

// Errors say which member hit them, by id only (never the email).
export function setErrorUser(id) {
  sentry?.then((s) => s?.setUser(id ? { id: String(id) } : null));
}
