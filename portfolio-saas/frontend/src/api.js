// Tiny API client: wraps fetch with JWT auth + auto-refresh on expiry.
// Keep it dependency-free; this is the whole networking layer.
import {
  API_ORIGIN,
  captureOfflineResponse,
  clearMobileData,
  getRefreshToken,
  isNative,
  prepareMobileAccount,
  setRefreshToken,
  shareExport,
} from "./mobile.js";
import { initPerf, perfNow, recordApi } from "./perf.js";

const API_BASE = import.meta.env.VITE_API_URL || (isNative ? API_ORIGIN : "");
initPerf(API_BASE);
export const SESSION_EXPIRED_EVENT = "lattice:session-expired";
let accessToken = null;
let refreshPromise = null;

// Whether this browser has ever held a session, so a first-time visitor does not
// pay for a refresh that can only fail.
//
// The refresh cookie is httpOnly and therefore unreadable, so asking the server
// is the only way to KNOW -- but a signed-out visitor does not need to know. Two
// requests fired on every anonymous page load, both answering 401, and the
// browser logs each one as a console error: `/api/auth/csrf/` then
// `/api/token/refresh/`. That is the same class of defect the `restoreSession`
// comment in App.jsx already fixed once ("a second red line in the console of
// every signed-out visitor") -- these are the remaining two, and they are what
// held Lighthouse's Best Practices at 0.96.
//
// Worst case this hint is missing while the cookie is still valid (the user
// cleared site data), and they sign in again. That is strictly better than two
// guaranteed failures on every first visit.
const SESSION_HINT = "lattice_session";

function hasSessionHint() {
  try {
    return localStorage.getItem(SESSION_HINT) === "1";
  } catch {
    // Private mode / storage disabled: fall back to asking the server, which is
    // the behaviour this replaced and is still correct, just chattier.
    return true;
  }
}

function setSessionHint(on) {
  try {
    if (on) localStorage.setItem(SESSION_HINT, "1");
    else localStorage.removeItem(SESSION_HINT);
  } catch {
    /* storage unavailable; hasSessionHint() already fails open */
  }
}

// The example portfolio (`openDemo`). It holds a token and nothing else: it never
// touches the session hint or the refresh cookie, so looking at the example
// cannot sign a member out of this browser. Kept per tab, so a reload stays in it.
const DEMO_KEY = "demo";
let demo = false;
try {
  demo = !isNative && sessionStorage.getItem(DEMO_KEY) === "1";
} catch {
  /* storage blocked: a reload leaves the example */
}
export const isDemo = () => demo;

function setDemo(on) {
  demo = on;
  accessToken = null;
  try {
    if (on) sessionStorage.setItem(DEMO_KEY, "1");
    else sessionStorage.removeItem(DEMO_KEY);
  } catch {
    /* as above */
  }
}

async function demoToken() {
  accessToken = (await request("/api/auth/demo/", { method: "POST" })).access;
  return accessToken;
}

/** Open the example portfolio. Resolves to its user, or throws and stays out. */
export async function openDemo() {
  setDemo(true);
  try {
    await demoToken();
    return await me();
  } catch (error) {
    setDemo(false);
    throw error;
  }
}

export const closeDemo = () => setDemo(false);

export const auth = {
  get token() {
    return accessToken;
  },
  set tokens({ access }) {
    accessToken = access || null;
    // Set on login AND on every successful refresh, which is the one place both
    // paths already converge.
    setSessionHint(!!access);
  },
  logout() {
    accessToken = null;
    setSessionHint(false);
  },
};

let sessionExpiresAt = null;
export const sessionExpiry = {
  get value() {
    return sessionExpiresAt;
  },
  set(iso) {
    sessionExpiresAt = iso || null;
  },
};

const cookie = (name) => document.cookie
  .split("; ")
  .find((part) => part.startsWith(`${name}=`))
  ?.split("=").slice(1).join("=");

async function csrfToken() {
  const existing = cookie("csrftoken");
  if (existing) return decodeURIComponent(existing);
  const response = await fetch(`${API_BASE}/api/auth/csrf/`, { credentials: "include" });
  if (!response.ok) return null;
  return (await response.json()).csrf_token;
}

async function refreshAccessToken() {
  if (refreshPromise) return refreshPromise;
  if (demo) {
    refreshPromise = demoToken().catch(() => null).finally(() => { refreshPromise = null; });
    return refreshPromise;
  }
  if (isNative) {
    refreshPromise = (async () => {
      const refresh = await getRefreshToken();
      if (!refresh) return null;
      const res = await fetch(`${API_BASE}/api/auth/mobile/refresh/`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ refresh }),
      });
      if (res.status === 401) {
        await clearMobileData();
        return null;
      }
      if (!res.ok) throw apiError(`Session refresh failed (${res.status}).`, res.status);
      const data = await res.json();
      await setRefreshToken(data.refresh);
      auth.tokens = data;
      sessionExpiry.set(data.session_expires_at);
      return data.access;
    })().finally(() => { refreshPromise = null; });
    return refreshPromise;
  }
  const post = (csrf) => fetch(`${API_BASE}/api/token/refresh/`, {
    method: "POST",
    credentials: "include",
    headers: { "Content-Type": "application/json", ...(csrf ? { "X-CSRFToken": csrf } : {}) },
    body: "{}",
  });
  refreshPromise = csrfToken().then(async (csrf) => {
    const res = await post(csrf);
    // A 429 is "slow down", not "signed out": `!res.ok -> null` below would
    // otherwise drop a valid session to the login screen. Retry once.
    if (res.status !== 429) return res;
    const wait = Math.min(Number(res.headers.get("Retry-After")) || 1, 5);
    await new Promise((resolve) => setTimeout(resolve, wait * 1000));
    return post(csrf);
  })
    .then(async (res) => {
      // The server says there is no session behind this browser's hint. Forget
      // the hint, or every later visit waits for the same refusal before it can
      // draw anything. Only on a 401: a 5xx says nothing about the session.
      if (res.status === 401) setSessionHint(false);
      if (!res.ok) return null;
      const data = await res.json();
      auth.tokens = data;
      sessionExpiry.set(data.session_expires_at);
      return data.access;
    })
    .finally(() => {
      refreshPromise = null;
    });
  return refreshPromise;
}

// Resolves null without touching the network when this browser has never held a
// session. `App.jsx` already treats null as "anonymous", which is a normal state.
export const mayHaveSession = () => isNative || hasSessionHint();
export const restoreSession = () =>
  (mayHaveSession() ? refreshAccessToken() : Promise.resolve(null));

export async function logoutSession(allDevices = false) {
  try {
    if (isNative) {
      const refresh = await getRefreshToken();
      if (allDevices) {
        await api("/api/auth/mobile/logout-all/", { method: "POST", body: {} });
        return;
      }
      try {
        await fetch(`${API_BASE}/api/auth/mobile/logout/`, {
          method: "POST",
          headers: {
            "Content-Type": "application/json",
            ...(auth.token ? { Authorization: `Bearer ${auth.token}` } : {}),
          },
          body: JSON.stringify({ refresh }),
        });
      } catch {
        // A sign-out while the connection is dropping still clears the device.
      }
      return;
    }
    const csrf = await csrfToken();
    await fetch(`${API_BASE}/api/auth/${allDevices ? "logout-all" : "logout"}/`, {
      method: "POST",
      credentials: "include",
      headers: {
        "Content-Type": "application/json",
        ...(csrf ? { "X-CSRFToken": csrf } : {}),
        ...(auth.token ? { Authorization: `Bearer ${auth.token}` } : {}),
      },
      body: "{}",
    });
  } finally {
    auth.logout();
    sessionExpiry.set(null);
    if (isNative) await clearMobileData();
  }
}

function expireSession() {
  if (demo) {
    setDemo(false);
    window.dispatchEvent(new CustomEvent(SESSION_EXPIRED_EVENT, { detail: { demo: true } }));
    return;
  }
  if (isNative) void clearMobileData().catch(() => {});
  auth.logout();
  sessionExpiry.set(null);
  window.dispatchEvent(new Event(SESSION_EXPIRED_EVENT));
}

function apiError(message, status, reason) {
  const error = new Error(message);
  error.status = status;
  // A machine-readable refusal ("no_recorded_cost"), so a page can answer an
  // expected state with a next step instead of a red error box.
  if (reason) error.reason = reason;
  return error;
}

// Identical GETs already in flight share one request. Pages mount several
// components that ask for the same thing at once (valuation, accounts, the asset
// catalog), and each used to cost the server a full computation. Only the
// in-flight window is shared -- nothing is cached after it settles -- and every
// caller after the first gets its own deep copy, so a component that sorts or
// edits its data in place cannot change another's.
const inflightGets = new Map();

export function api(path, options = {}) {
  const { method = "GET", body } = options;
  if (method !== "GET" || body !== undefined || options._retried) return request(path, options);
  const key = `${auth.token || ""} ${path}`;
  const shared = inflightGets.get(key);
  if (shared) return shared.then((data) => (data == null ? data : structuredClone(data)));
  const pending = request(path, options).finally(() => inflightGets.delete(key));
  inflightGets.set(key, pending);
  return pending;
}

async function request(path, { method = "GET", body, _retried = false } = {}) {
  // A FormData body reaches fetch untouched: stringifying it would send the
  // literal "[object FormData]", and declaring Content-Type ourselves would
  // strip the multipart boundary only the browser can generate. Uploads go
  // through here so they keep the 401 refresh-and-replay below.
  const isForm = typeof FormData !== "undefined" && body instanceof FormData;
  const headers = isForm ? {} : { "Content-Type": "application/json" };
  if (auth.token) headers.Authorization = `Bearer ${auth.token}`;
  const startedAt = perfNow();
  let res;
  try {
    res = await fetch(`${API_BASE}${path}`, {
      method,
      credentials: isNative ? "omit" : "include",
      headers,
      body: isForm ? body : body ? JSON.stringify(body) : undefined,
    });
  } catch (error) {
    recordApi(path, method, 0, perfNow() - startedAt);
    // fetch rejects with browser wording ("Failed to fetch", "Load failed").
    if (error instanceof TypeError) throw new Error("Could not reach the server. Check your connection and try again.");
    throw error;
  }
  recordApi(path, method, res.status, perfNow() - startedAt);

  // On expiry, try one silent refresh then replay the original request.
  if (res.status === 401 && !_retried && auth.token) {
    const fresh = await refreshAccessToken();
    if (fresh) return api(path, { method, body, _retried: true });
    expireSession();
    throw apiError("Session expired", 401);
  }
  if (!res.ok) {
    const detail = await res.json().catch(() => ({}));
    // `statusText` is ALWAYS "" over HTTP/2, which is what production serves. So
    // any error the body didn't explain arrived as an Error with an empty
    // message, and the UI fell back to a bare "Something went wrong." with
    // nothing to act on. Say at least what the server said.
    const failure = apiError(
      extractError(detail) || res.statusText || `Request failed (${res.status}).`,
      res.status,
      typeof detail?.reason === "string" ? detail.reason : undefined
    );
    // The CSV importer names the line at fault.
    if (Number.isInteger(detail?.row)) failure.row = detail.row;
    if (Number.isInteger(detail?.retry_after)) failure.retryAfter = detail.retry_after;
    throw failure;
  }
  if (res.status === 204) return null;
  const data = await res.json();
  if (method === "GET") captureOfflineResponse(path, data);
  return data;
}

// DRF errors come in several shapes: {"detail": "..."} for auth/permission,
// {"field": ["msg", ...]} for validation, {"non_field_errors": [...]} for
// object-level. Flatten whichever we got into one readable line so the UI never
// shows a bare "{}" or "[object Object]".
function extractError(detail) {
  if (!detail || typeof detail !== "object") return String(detail || "");
  if (typeof detail.detail === "string") return detail.detail;
  const parts = [];
  for (const [field, val] of Object.entries(detail)) {
    const msg = Array.isArray(val) ? val.join(" ") : String(val);
    parts.push(field === "non_field_errors" ? msg : `${field}: ${msg}`);
  }
  return parts.join(" · ");
}

// Auth
export const registrationStatus = () => api("/api/auth/registration/");
// Sign-up answers 202 with no tokens: the account exists but cannot sign in
// until the emailed link is opened. `website` is the honeypot -- a person never
// sees the field, so anything in it is a bot and the server quietly drops it.
export const register = (email, password, website = "") =>
  api(isNative ? "/api/auth/mobile/register/" : "/api/auth/register/", {
    method: "POST", body: { email, password, website },
  });
export const confirmEmail = ({ uid, token }) =>
  api("/api/auth/verify-email/", { method: "POST", body: { uid, token } });
export const resendConfirmation = (email) =>
  api("/api/auth/verify-email/resend/", { method: "POST", body: { email } });
const keepNativeSession = async (data) => {
  if (isNative) {
    await prepareMobileAccount(data.user.id);
    await setRefreshToken(data.refresh);
  }
  return data;
};
export const login = (email, password) =>
  api(isNative ? "/api/auth/mobile/login/" : "/api/auth/login/", {
    method: "POST", body: { email, password },
  }).then(keepNativeSession);
// Phone codes. One pair for sign-in and sign-up alike: the server decides which
// it was, and only after the code proves who holds the number.
export const requestPhoneCode = (phone) =>
  api("/api/auth/phone/code/", { method: "POST", body: { phone } });
export const phoneSignIn = (phone, code) =>
  api(isNative ? "/api/auth/mobile/phone/sign-in/" : "/api/auth/phone/sign-in/", {
    method: "POST", body: { phone, sms_code: code },
  }).then(keepNativeSession);
export const requestPhoneLink = (phone, password) =>
  api("/api/auth/phone/link/code/", { method: "POST", body: { phone, password } });
export const linkPhone = (phone, code) =>
  api("/api/auth/phone/link/", { method: "POST", body: { phone, sms_code: code } });
export const unlinkPhone = (password) =>
  api("/api/auth/phone/link/", { method: "DELETE", body: { password } });
export const requestDeleteCode = () =>
  api("/api/auth/phone/delete-code/", { method: "POST", body: {} });
export const requestPasswordReset = (email) =>
  api("/api/auth/password-reset/", { method: "POST", body: { email } });
export const confirmPasswordReset = ({ uid, token, newPassword, confirmPassword }) =>
  api("/api/auth/password-reset/confirm/", {
    method: "POST",
    body: {
      uid,
      token,
      new_password: newPassword,
      confirm_password: confirmPassword,
    },
  });
export const me = () => api("/api/auth/me/");
export const setRiskProfile = (riskProfile) =>
  api("/api/auth/me/", { method: "PATCH", body: { risk_profile: riskProfile } });
export const updateProfile = ({ firstName, lastName }) =>
  api("/api/auth/me/", {
    method: "PATCH",
    body: { first_name: firstName, last_name: lastName },
  });
export const changePassword = ({ oldPassword, newPassword, confirmPassword }) =>
  api(isNative ? "/api/auth/mobile/change-password/" : "/api/auth/change-password/", {
    method: "POST",
    body: {
      old_password: oldPassword,
      new_password: newPassword,
      confirm_password: confirmPassword,
    },
  }).then(async (data) => {
    // The server rotates every token when a password changes, so the access
    // token in hand is dead the moment this returns. Adopting the fresh pair it
    // hands back is what keeps the user signed in instead of bouncing them to
    // the login screen for having successfully changed their password.
    if (isNative) await setRefreshToken(data.refresh);
    auth.tokens = data;
    return data;
  });
// `proof` is the password, or `{ code }` for a phone-only member who has none.
export const deleteAccount = (proof) =>
  api("/api/auth/me/", {
    method: "DELETE",
    body: { ...(proof?.code ? { sms_code: proof.code } : { password: proof }), confirmation: "DELETE" },
  }).then(async (data) => {
    if (isNative) await clearMobileData();
    return data;
  });

/**
 * Everything this account holds, as a zip.
 *
 * Not routed through `api()`: the response is a binary archive, and that helper
 * ends in `res.json()`. Refresh-on-401 is not replicated here either — this is
 * a deliberate click, and asking the user to click it again beats a second
 * download path that can silently diverge from the first.
 */
export async function downloadExport() {
  const res = await fetch(`${API_BASE}/api/auth/export/`, {
    credentials: isNative ? "omit" : "include",
    headers: auth.token ? { Authorization: `Bearer ${auth.token}` } : {},
  });
  if (!res.ok) throw apiError(`Export failed (${res.status}).`, res.status);
  const blob = await res.blob();
  if (isNative) return shareExport(blob);
  const url = URL.createObjectURL(blob);
  const link = document.createElement("a");
  link.href = url;
  link.download = "holdings-export.zip";
  document.body.appendChild(link);
  link.click();
  link.remove();
  URL.revokeObjectURL(url);
}

export async function downloadArchivedFiling(symbol, extractionId, days = 365, _retried = false) {
  const path = `/api/explore/stocks/${encodeURIComponent(symbol)}/evidence/${extractionId}/${qs({ days })}`;
  const res = await fetch(`${API_BASE}${path}`, {
    credentials: "include",
    headers: auth.token ? { Authorization: `Bearer ${auth.token}` } : {},
  });
  if (res.status === 401 && !_retried && auth.token) {
    const fresh = await refreshAccessToken();
    if (fresh) return downloadArchivedFiling(symbol, extractionId, days, true);
    expireSession();
    throw apiError("Session expired", 401);
  }
  if (!res.ok) {
    const detail = await res.json().catch(() => ({}));
    throw apiError(extractError(detail) || `Archived filing unavailable (${res.status}).`, res.status);
  }
  const type = res.headers.get("Content-Type") || "";
  const extension = type.includes("text/html") ? "html"
    : type.includes("spreadsheetml") ? "xlsx"
    : type.includes("ms-excel") ? "xls"
    : type.includes("application/pdf") ? "pdf" : "bin";
  const url = URL.createObjectURL(await res.blob());
  const link = document.createElement("a");
  link.href = url;
  link.download = `codal-extraction-${extractionId}.${extension}`;
  document.body.appendChild(link);
  link.click();
  link.remove();
  URL.revokeObjectURL(url);
}
export const listAssets = () => api("/api/assets/");
export const searchAssetCatalog = (assetClass, q = "") =>
  api(`/api/assets/catalog/${qs({ asset_class: assetClass, q })}`);
export const ensureAsset = (source, symbol) =>
  api("/api/assets/ensure/", { method: "POST", body: { source, symbol } });
export const listAccounts = () => api("/api/accounts/");
export const createAccount = (name, broker = "", goal = "") =>
  api("/api/accounts/", { method: "POST", body: { name, broker, goal } });
export const addHolding = (accountId, assetKey, quantity) =>
  api(`/api/accounts/${accountId}/holdings/`, {
    method: "POST",
    body: { asset_key: assetKey, quantity: Number(quantity) },
  });

// A property is described by its size and what a square meter is worth, in
// millions of Toman — never by a bare "quantity". `newPropertyName` mints a new
// one; passing `assetKey` instead revalues a property already held.
// `pricePerSqmMillion` is what a meter is worth NOW; `purchasePricePerSqmMillion`
// is what one COST. Two different questions about the same property, and
// answering the second with the first restates the purchase at today's market.
export const addProperty = (
  accountId,
  { name, areaSqm, pricePerSqmMillion, purchasePricePerSqmMillion, mortgageTomans, occurredAt }
) =>
  api(`/api/accounts/${accountId}/holdings/`, {
    method: "POST",
    body: {
      new_property_name: name,
      area_sqm: Number(areaSqm),
      price_per_sqm_million: Number(pricePerSqmMillion),
      ...(purchasePricePerSqmMillion
        ? { purchase_price_per_sqm_million: Number(purchasePricePerSqmMillion) }
        : {}),
      ...(mortgageTomans ? { mortgage_deduction_tomans: Number(mortgageTomans) } : {}),
      ...(occurredAt ? { occurred_at: occurredAt } : {}),
    },
  });

const numeric = (key, value) =>
  value == null || value === "" ? {} : { [key]: Number(value) };

export const updateHolding = (
  accountId,
  id,
  {
    quantity, unitPriceTomans, areaSqm, pricePerSqmMillion,
    purchasePricePerSqmMillion, displayName, isHidden, occurredAt, confirmSellAll,
  } = {}
) =>
  api(`/api/accounts/${accountId}/holdings/${id}/`, {
    method: "PATCH",
    body: {
      ...numeric("quantity", quantity),
      ...(confirmSellAll ? { confirm_sell_all: true } : {}),
      ...numeric("unit_price_tomans", unitPriceTomans),
      ...numeric("area_sqm", areaSqm),
      ...numeric("price_per_sqm_million", pricePerSqmMillion),
      ...numeric("purchase_price_per_sqm_million", purchasePricePerSqmMillion),
      ...(displayName != null ? { display_name: displayName } : {}),
      ...(isHidden != null ? { is_hidden: isHidden } : {}),
      ...(occurredAt ? { occurred_at: occurredAt } : {}),
    },
  });
export const removeHolding = (accountId, id) =>
  api(`/api/accounts/${accountId}/holdings/${id}/`, { method: "DELETE" });

// Buy/sell: the ledger write path. Appends a Transaction, updates the holding
// balance, and stamps a net-worth snapshot — all atomically on the backend.
export const trade = (
  accountId,
  { assetKey, side, quantity, note = "", timestamp = null, priceTomans = null }
) =>
  api(`/api/accounts/${accountId}/trades/`, {
    method: "POST",
    body: {
      asset_key: assetKey,
      side,
      quantity: Number(quantity),
      note,
      ...(timestamp ? { timestamp } : {}),
      // Omitted means "use the market price for that date"; the backend resolves
      // it from the warehouse rather than the client guessing.
      ...numeric("price_tomans", priceTomans),
    },
  });
export const getPerformance = (accountId, basis = "nominal_toman") =>
  api(`/api/accounts/${accountId}/performance/?basis=${basis}`);
export const accountDataQuality = (accountId) =>
  api(`/api/accounts/${accountId}/data-quality/`);

// The account ledger: add, edit, and delete trades. Holdings without history
// appear as position rows. accountId null = every portfolio.
export const listLedger = (accountId) =>
  accountId ? api(`/api/accounts/${accountId}/ledger/`) : api("/api/ledger/");
export const createLedgerEntry = (accountId, entry) =>
  api(`/api/accounts/${accountId}/ledger/`, { method: "POST", body: entry });
export const updateLedgerEntry = (accountId, entryId, body) =>
  api(`/api/accounts/${accountId}/ledger/${entryId}/`, { method: "PATCH", body });
export const restoreLedgerEntry = (accountId, entryId) =>
  api(`/api/accounts/${accountId}/ledger/${entryId}/`, { method: "POST" });
export const deleteLedgerEntry = (accountId, entryId) =>
  api(`/api/accounts/${accountId}/ledger/${entryId}/`, { method: "DELETE" });
export const watchlist = () => api("/api/watchlist/");
export const watch = (symbol) => api("/api/watchlist/", { method: "POST", body: { symbol } });
export const unwatch = (symbol) =>
  api(`/api/watchlist/${encodeURIComponent(symbol)}/`, { method: "DELETE" });
// Alerts, and the messages they leave.
export const listAlerts = () => api("/api/alerts/");
export const alertOptions = () => api("/api/alerts/options/");
export const createAlert = (body) => api("/api/alerts/", { method: "POST", body });
export const setAlertActive = (id, isActive) =>
  api(`/api/alerts/${id}/`, { method: "PATCH", body: { is_active: isActive } });
export const deleteAlert = (id) => api(`/api/alerts/${id}/`, { method: "DELETE" });
export const alertUnread = () => api("/api/alerts/unread/");
export const alertMessages = (before) =>
  api(`/api/alerts/messages/${before ? `?before=${before}` : ""}`);
/** `{ ids: [...] }`, or `{ up_to: id }` for everything up to that message. */
export const readAlertMessages = (body) =>
  api("/api/alerts/messages/read/", { method: "POST", body });
// Capital increases the warehouse detected on the user's TSE holdings.
export const corporateActionSuggestions = () => api("/api/corporate-actions/");
export const acceptCorporateAction = (accountId, { symbol, date, quantity }) =>
  api(`/api/accounts/${accountId}/corporate-actions/accept/`, {
    method: "POST", body: { symbol, date, quantity },
  });
export const dismissCorporateAction = (accountId, { symbol, date }) =>
  api(`/api/accounts/${accountId}/corporate-actions/dismiss/`, {
    method: "POST", body: { symbol, date },
  });
export const reverseLedgerEntry = (accountId, entryId) =>
  api(`/api/accounts/${accountId}/ledger/${entryId}/reverse/`, { method: "POST", body: {} });
export const updateLedgerHolding = (accountId, holdingId, quantity) =>
  api(`/api/accounts/${accountId}/ledger/holdings/${holdingId}/`, {
    method: "PATCH",
    body: { quantity: Number(quantity) },
  });
export const deleteLedgerHolding = (accountId, holdingId) =>
  api(`/api/accounts/${accountId}/ledger/holdings/${holdingId}/`, { method: "DELETE" });

async function uploadLedgerFile(accountId, file, action) {
  if (!file) throw new Error("Choose a CSV file first.");
  const form = new FormData();
  form.append("file", file);
  // Through `api()`, not a bare fetch: an access token lives 30 minutes, and a
  // hand-rolled upload surfaced an expired one as an unexplained import error
  // -- no silent refresh, and no session-expired banner either. `downloadExport`
  // opts out because it reads a binary response; this endpoint answers JSON.
  return api(`/api/accounts/${accountId}/imports/${action}/`, {
    method: "POST",
    body: form,
  });
}

export const previewLedgerImport = (accountId, file) =>
  uploadLedgerFile(accountId, file, "preview");
export const commitLedgerImport = (accountId, file) =>
  uploadLedgerFile(accountId, file, "commit");

export const listLiabilities = (accountId) =>
  api(`/api/accounts/${accountId}/liabilities/`);
// A liability is either a plain balance or a repayment schedule, and the
// difference is which fields are null. They are sent as explicit nulls rather
// than omitted: switching a loan back to a typed balance has to CLEAR the
// terms, and `Liability.balance_basis` falls back a rung at a time, so a
// leftover start date keeps it amortizing from figures the form stopped
// showing. One body shape, so create and edit cannot drift apart.
const liabilityBody = ({
  label,
  kind,
  lender,
  assetKey = null,
  amountTomans = null,
  principalTomans = null,
  annualRatePct = null,
  termMonths = null,
  monthlyInstallmentTomans = null,
  startedOn = null,
}) => {
  const decimal = (v) => (v === null || v === undefined || v === "" ? null : Number(v));
  return {
    ...(label != null ? { label } : {}),
    ...(kind != null ? { kind } : {}),
    ...(lender != null ? { lender } : {}),
    asset_key: assetKey || null,
    amount_tomans: decimal(amountTomans),
    principal_tomans: decimal(principalTomans),
    annual_rate_pct: decimal(annualRatePct),
    term_months: termMonths === null || termMonths === "" ? null : Number(termMonths),
    monthly_installment_tomans: decimal(monthlyInstallmentTomans),
    started_on: startedOn || null,
  };
};

export const createLiability = (accountId, fields) =>
  api(`/api/accounts/${accountId}/liabilities/`, {
    method: "POST",
    body: liabilityBody(fields),
  });
// Named for what it does, not for the verb it rides on. `liabilityBody` always
// emits every schedule key, so an omitted field is sent as an explicit null and
// is CLEARED -- which is the point when a loan reverts to a typed balance, and a
// trap for anyone who reads "update ... PATCH" and passes only the field they
// meant to change. `replaceLiability(a, id, { label })` would unlink the asset,
// wipe the terms, and be rejected by the `amount_tomans` guard on the way out.
export const replaceLiability = (accountId, id, fields) =>
  api(`/api/accounts/${accountId}/liabilities/${id}/`, {
    method: "PATCH",
    body: liabilityBody(fields),
  });
export const deleteLiability = (accountId, id) =>
  api(`/api/accounts/${accountId}/liabilities/${id}/`, { method: "DELETE" });

// Valuation & pricing
//
// `account` is the active-portfolio id (null = "All portfolios", the aggregate).
// It threads `?account=` into the per-portfolio endpoints so the whole UI scopes
// to the portfolio selected in the top bar.
const accountParam = (account) => (account ? `account=${account}` : "");
export const valuation = (account = null, basis = null) => {
  let url = `/api/valuation/`;
  const params = [];
  if (account) params.push(`account=${account}`);
  if (basis) params.push(`basis=${basis}`);
  if (params.length > 0) {
    url += "?" + params.join("&");
  }
  return api(url);
};
// Net-worth history for the trend chart. account=None -> aggregate series;
// an account id -> that portfolio's per-account snapshot series.
// `includeReal` asks a nominal series to carry its inflation-adjusted twin
// (`data.real`), so the "vs inflation" view needs no second request.
/** Each holding's change over a day, 30, 90 and 365 days, and the totals of it. */
export const valuationChanges = (account = null) =>
  api(`/api/valuation/changes/${account ? `?account=${account}` : ""}`);

export const snapshots = (days = 30, account = null, basis = null, { includeReal = false } = {}) => {
  let url = `/api/snapshots/?days=${days}`;
  if (account) url += `&${accountParam(account)}`;
  if (basis) url += `&basis=${basis}`;
  if (includeReal) url += "&include_real=1";
  return api(url);
};

/** The shared `{asset_key: unit price}` map: Rial for a stock, Toman otherwise. */
export const latestPrices = () => api("/api/prices/latest/");

// `days` is a calendar window, not a row count: the warehouse prints about one
// row a day but the live fallback ticks every two minutes, so a row cap meant
// the same number bought a year of one asset and half a day of another.
export const priceHistory = (assetKey, days = 365) =>
  api(`/api/prices/history/?asset=${encodeURIComponent(assetKey)}&days=${days}`);

export const exploreStocks = (query = "") =>
  api(`/api/explore/stocks/?q=${encodeURIComponent(query)}`);
export const stockDossier = (symbol, days = 365) =>
  api(`/api/explore/stocks/${encodeURIComponent(symbol)}/?days=${days}`);
export const researchSettings = () => api("/api/research/settings/");
export const researchRun = (runId) => api(`/api/research/runs/${runId}/`);
export const runResearch = (symbol, question, maxCostUsd) =>
  api("/api/research/runs/", {
    method: "POST", body: { symbol, question, max_cost_usd: maxCostUsd },
  });

/**
 * With no `subject`, answers what the pickers may offer; with one, replays its
 * real purchases into each of `targets` (the server's defaults when omitted).
 * `days` omitted means "as far back as my own history goes".
 */
export const comparison = (account = null, { subject, targets, days } = {}) => {
  const params = new URLSearchParams();
  if (account) params.set("account", account);
  if (subject) params.set("subject", subject);
  if (targets?.length) params.set("targets", targets.join(","));
  if (days != null) params.set("days", String(days));
  const qs = params.toString();
  return api(`/api/comparison/${qs ? `?${qs}` : ""}`);
};

/** Every recorded purchase still held, against the same money in gold, the dollar… */
export const purchaseComparison = (account = null) =>
  api(`/api/comparison/?view=purchases${account ? `&account=${account}` : ""}`);

export const benchmarks = (account = null, { basis, window } = {}) => {
  const params = new URLSearchParams();
  if (account) params.set("account", account);
  if (basis) params.set("basis", basis);
  if (window != null) params.set("window", String(window));
  const qs = params.toString();
  return api(`/api/analytics/benchmarks/${qs ? `?${qs}` : ""}`);
};

// Candidates ranked by what they would do to portfolio RISK, not by past return.
export const diversifiers = (account = null, { basis, window } = {}) => {
  const params = new URLSearchParams();
  if (account) params.set("account", account);
  if (basis) params.set("basis", basis);
  if (window != null) params.set("window", String(window));
  const qs = params.toString();
  return api(`/api/analytics/diversifiers/${qs ? `?${qs}` : ""}`);
};

// Analytics & optimization, scoped to the active portfolio via ?account=.
export const analytics = (account = null, { basis, window } = {}) => {
  const params = new URLSearchParams();
  if (account) params.set("account", account);
  if (basis) params.set("basis", basis);
  if (window != null) params.set("window", String(window));
  const qs = params.toString();
  return api(`/api/analytics/${qs ? `?${qs}` : ""}`);
};
export const insights = (account = null) => {
  const params = new URLSearchParams();
  if (account) params.set("account", account);
  const qs = params.toString();
  return api(`/api/insights/${qs ? `?${qs}` : ""}`);
};
export const frontier = (account = null, { window } = {}) => {
  const params = new URLSearchParams();
  if (account) params.set("account", account);
  if (window != null) params.set("window", String(window));
  const qs = params.toString();
  return api(`/api/optimization/frontier/${qs ? `?${qs}` : ""}`);
};
// ~200 bootstrap re-solves. Never fetched with the page — the caller gates it
// behind an explicit request and gives it a longer timeout than the default.
export const robustness = (account = null, { scenario, window, targetVolatility } = {}) => {
  const params = new URLSearchParams(accountParam(account) || "");
  if (scenario) params.set("scenario", scenario);
  if (window != null) params.set("window", String(window));
  if (targetVolatility != null) params.set("target_volatility", String(targetVolatility));
  const s = params.toString();
  return api(`/api/optimization/robustness/${s ? `?${s}` : ""}`);
};
export const guidance = (account = null) => api(`/api/guidance/${qs({ account })}`);

function qs(params) {
  const u = new URLSearchParams();
  Object.entries(params || {}).forEach(([k, v]) => {
    if (v != null && v !== "") u.set(k, String(v));
  });
  const s = u.toString();
  return s ? `?${s}` : "";
}

export const adminOverview = (params) => api(`/api/admin/overview/${qs(params)}`);
export const adminWorkflows = (params) => api(`/api/admin/workflows/${qs(params)}`);
export const adminArchiveStates = (params) => api(`/api/admin/archive-states/${qs(params)}`);
export const adminArchiveRetry = (ids) =>
  api("/api/admin/archive-states/retry/", { method: "POST", body: { ids, confirm: true } });
export const adminAssets = (params) => api(`/api/admin/assets/${qs(params)}`);
// Under /api/auth/, not /api/admin/: this is an accounts-app endpoint that
// is admin-only, and the two admin surfaces are mounted separately.
export const adminPasswordResetLink = (email) =>
  api("/api/auth/admin/password-reset-link/", { method: "POST", body: { email } });
export const adminUsers = (params) => api(`/api/auth/admin/users/${qs(params)}`);
// `is_active` is the whole ban mechanism: clearing it rejects the access token
// immediately and the server also revokes outstanding refresh tokens.
export const adminSetUserActive = (id, isActive) =>
  api(`/api/auth/admin/users/${id}/`, { method: "PATCH", body: { is_active: isActive } });
export const adminAssetEvidence = (key) =>
  api(`/api/admin/assets/${encodeURIComponent(key)}/evidence/`);
export const adminAssetRetry = (key) =>
  api(`/api/admin/assets/${encodeURIComponent(key)}/retry/`, { method: "POST", body: { confirm: true } });
export const adminAssetRecomputeIntegrity = (key) =>
  api(`/api/admin/assets/${encodeURIComponent(key)}/recompute-integrity/`, { method: "POST", body: { confirm: true } });
export const adminAssetRefresh = (key) =>
  api(`/api/admin/assets/${encodeURIComponent(key)}/refresh/`, { method: "POST", body: { confirm: true } });
