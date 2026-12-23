import { Link } from "react-router-dom";
import { useState } from "react";
import {
  auth,
  login,
  me,
  phoneSignIn,
  register,
  registrationStatus,
  requestPasswordReset,
  requestPhoneCode,
  resendConfirmation,
  sessionExpiry,
} from "../api.js";
import { useApi } from "../useApi.js";
import Logo from "./Logo.jsx";
import PhoneCode from "./PhoneCode.jsx";
import { Button, Input } from "./ui.jsx";
import LanguageToggle from "./LanguageToggle.jsx";
import { useT } from "../i18n.js";

const EMAIL_RE = /^[^\s@]+@[^\s@]+\.[^\s@]+$/;

function getPasswordChecks(pw, confirmPw = "", registering = false) {
  const checks = [
    { id: "length", ok: pw.length >= 8, label: "At least 8 characters" },
    { id: "mixed", ok: /[a-z]/.test(pw) && /[A-Z]/.test(pw), label: "Uppercase & lowercase letters" },
    { id: "number_symbol", ok: /\d/.test(pw) || /[^\w\s]/.test(pw), label: "Number or symbol" },
    { id: "not_digits", ok: pw.length > 0 && !/^\d+$/.test(pw), label: "Not all numbers" },
  ];
  if (registering) {
    checks.push({
      id: "match",
      ok: Boolean(pw && confirmPw && pw === confirmPw),
      label: "Passwords match",
    });
  }
  return checks;
}

function calculateStrength(pw, checks) {
  if (!pw) return { score: 0, label: "", color: "transparent" };
  const passed = checks.filter((c) => c.id !== "match" && c.ok).length;
  if (passed <= 1) return { score: 25, label: "Weak", color: "var(--c-critical)" };
  if (passed === 2 || passed === 3) return { score: 65, label: "Medium", color: "var(--c-warn)" };
  return { score: 100, label: "Strong", color: "var(--c-good)" };
}

function friendlyError(msg) {
  const lower = (msg || "").toLowerCase();
  if (lower.includes("email") && (lower.includes("exists") || lower.includes("already"))) {
    return "An account with this email address already exists. Try signing in instead.";
  }
  if (lower.includes("no active account") || lower.includes("credentials") || lower.includes("incorrect")) {
    return "Invalid email address or password. Please check your credentials and try again.";
  }
  if (
    lower.includes("unavailable") ||
    lower.includes("server") ||
    lower.includes("network") ||
    lower.includes("failed to fetch")
  ) {
    return "The service is temporarily unavailable. Please try again.";
  }
  return msg || "An unexpected error occurred.";
}

function LegalLine({ t }) {
  return (
    <p className="mt-3 text-center text-xs text-muted" data-testid="auth-legal">
      {t("By creating an account you accept the")}{" "}
      <Link to="/terms" target="_blank" className="underline">{t("Terms of Use")}</Link>{" "}
      {t("and the")}{" "}
      <Link to="/privacy" target="_blank" className="underline">{t("Privacy Notice")}</Link>.
    </p>
  );
}

export default function Auth({ onAuthed, initialMode = "login" }) {
  const t = useT();
  const registration = useApi(registrationStatus, []);
  const [mode, setMode] = useState(initialMode);
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [confirmPassword, setConfirmPassword] = useState("");
  const [showPw, setShowPw] = useState(false);
  const [showConfirmPw, setShowConfirmPw] = useState(false);
  const [error, setError] = useState("");
  const [fieldError, setFieldError] = useState({});
  const [busy, setBusy] = useState(false);
  const [resetSent, setResetSent] = useState(false);
  // "signup" after an account was created, "resend" after a link was re-sent:
  // both mean "go and open your inbox", and both lock the form until the mode
  // changes so a second click cannot create a second pending account.
  const [confirmSent, setConfirmSent] = useState("");
  const [unconfirmed, setUnconfirmed] = useState(false);
  const [website, setWebsite] = useState("");

  // The phone comes first wherever the server can send codes. Null until the
  // visitor picks, and typing an email address counts as picking.
  const [method, setMethod] = useState(null);
  const phoneOffered = registration.data?.phone_sign_in === true;
  const byPhone = phoneOffered && method !== "email";

  const registering = mode === "signup";
  const forgetting = mode === "forgot";
  const emailValid = EMAIL_RE.test(email.trim());
  const checks = getPasswordChecks(password, confirmPassword, registering);
  const strength = calculateStrength(password, checks);
  // `registration_open` is also true when only phone sign-up works.
  const registrationOpen =
    (registration.data?.email_sign_up_open ?? registration.data?.registration_open) === true;
  const registrationClosed = registering && !registrationOpen;
  // Both flags fail closed: until the status request resolves (or if it fails)
  // `data` is null, so we neither offer a signup tab nor promise a reset email.
  // Hiding something briefly is recoverable; offering a button that silently
  // does nothing is what this replaces.
  const selfServiceReset = registration.data?.self_service_reset === true;
  const passwordValid = Boolean(password) && (!registering || checks.every((check) => check.ok));
  const canSubmit = emailValid && (forgetting || passwordValid) && !registrationClosed;

  const switchMode = (next) => {
    setMode(next);
    setError("");
    setFieldError({});
    setResetSent(false);
    setConfirmSent("");
    setUnconfirmed(false);
  };

  const handleEmailChange = (value) => {
    setMethod("email");
    setEmail(value);
    if (value && !EMAIL_RE.test(value.trim())) {
      setFieldError((cur) => ({ ...cur, email: "Enter a valid email address." }));
    } else {
      setFieldError((cur) => {
        const next = { ...cur };
        delete next.email;
        return next;
      });
    }
  };

  const handlePasswordChange = (value) => {
    setPassword(value);
    if (!value) {
      setFieldError((cur) => ({ ...cur, password: "Password is required." }));
    } else {
      setFieldError((cur) => {
        const next = { ...cur };
        delete next.password;
        return next;
      });
    }
  };

  const enter = async (data) => {
    auth.tokens = data;
    sessionExpiry.set(data.session_expires_at);
    onAuthed(await me());
  };

  async function submit(e) {
    e.preventDefault();
    if (busy) return;
    setBusy(true);
    setError("");
    setFieldError({});
    try {
      if (forgetting) {
        await requestPasswordReset(email.trim());
        setResetSent(true);
        return;
      }
      if (registering) {
        await register(email.trim(), password, website);
        setConfirmSent("signup");
        return;
      }
      await enter(await login(email.trim(), password));
    } catch (err) {
      if (err.reason === "email_unconfirmed") {
        setUnconfirmed(true);
        return;
      }
      if (err.reason === "login_locked") {
        setError("Too many failed sign-ins for this address. Try again in 15 minutes, or reset your password.");
        return;
      }
      if (err.reason === "signup_daily_cap") {
        setError("Sign-ups are full for today. Please try again tomorrow.");
        return;
      }
      const msg = err.message || "";
      const lower = msg.toLowerCase();
      if (lower.includes("email")) {
        setFieldError({ email: msg });
      } else if (lower.includes("password") && !lower.includes("incorrect")) {
        setFieldError({ password: msg });
      }
      setError(friendlyError(msg));
    } finally {
      setBusy(false);
    }
  }

  async function resend() {
    if (busy) return;
    setBusy(true);
    try {
      await resendConfirmation(email.trim());
      setUnconfirmed(false);
      setConfirmSent("resend");
    } catch (err) {
      setError(friendlyError(err.message || ""));
    } finally {
      setBusy(false);
    }
  }

  // The code step has its own form, and a form cannot sit inside another.
  const Card = byPhone ? "div" : "form";

  return (
    <div className="flex min-h-screen items-center justify-center px-4">
      <main>
      <Card
        data-testid="auth-card"
        className="w-full max-w-md rounded-xl border border-border bg-panel p-5"
        {...(byPhone ? {} : { onSubmit: submit, noValidate: true })}
      >
        <div className="mb-6">
          {/* Signed out there is no header, so the language switch lives on
              the card: a Persian reader on an English browser had no way in. */}
          <div className="flex items-center justify-between gap-3">
            <h1 className="flex items-center gap-2 text-xl font-semibold text-text">
              <Logo size={36} />
              <span>Holdings</span>
            </h1>
            <LanguageToggle />
          </div>
          <p className="mt-1 text-sm text-muted">
            {t(byPhone
              ? "Sign in or create an account with your mobile number. We send you a one-time code."
              : forgetting
              ? "Enter the email on the account. If it exists, we send a reset link."
              : registering
                ? "Create your account to start tracking multi-asset portfolios live."
                : "Welcome back! Sign in to access your portfolios and analytics.")}
          </p>
        </div>

        {byPhone ? (
          <>
            {registration.data.phone_sign_up_open === false && (
              <div
                data-testid="auth-registration-closed"
                role="status"
                className="mb-4 rounded-lg border border-[var(--c-warn-text)] bg-panel-2 px-4 py-3 text-sm text-[var(--c-warn-text)]"
              >
                {t("New memberships are currently closed. Existing users can still sign in.")}
              </div>
            )}
            <PhoneCode
              testId="auth-phone"
              send={requestPhoneCode}
              check={async (phone, code) => enter(await phoneSignIn(phone, code))}
            />
            <LegalLine t={t} />
            <p className="mt-4 border-t border-border pt-4 text-center text-xs text-muted" data-testid="auth-phone-email-hint">
              {t("Already have an account with email? Sign in with email first, then add your number from the account menu.")}
            </p>
            <div className="mt-2 text-center">
              <Button variant="link" data-testid="auth-use-email" onClick={() => setMethod("email")}>
                Use email and password
              </Button>
            </div>
          </>
        ) : (
        <>
        <div
          role="tablist"
          aria-label={t("Authentication mode")}
          className="mb-4 inline-flex gap-1 rounded-lg border border-border bg-panel-2 p-1"
        >
          <button
            type="button"
            role="tab"
            aria-selected={mode === "login"}
            data-testid="auth-toggle-login"
            onClick={() => switchMode("login")}
            className={`min-h-9 rounded-md px-3 text-sm font-medium transition-colors sm:min-h-7 ${
              mode === "login" ? "bg-panel text-text shadow-[0_0_0_1px_var(--c-border),0_1px_2px_rgb(0_0_0/0.08)]" : "text-muted hover:text-text"
            }`}
          >
            {t("Sign in")}
          </button>
          {registrationOpen && (
            <button
              type="button"
              role="tab"
              aria-selected={mode === "signup"}
              data-testid="auth-toggle-register"
              onClick={() => switchMode("signup")}
              className={`min-h-9 rounded-md px-3 text-sm font-medium transition-colors sm:min-h-7 ${
                mode === "signup" ? "bg-panel text-text shadow-[0_0_0_1px_var(--c-border),0_1px_2px_rgb(0_0_0/0.08)]" : "text-muted hover:text-text"
              }`}
            >
              {t("Create account")}
            </button>
          )}
        </div>

        {error && (
          <div
            data-testid="auth-error-banner"
            role="alert"
            aria-live="polite"
            className="mb-4 rounded-lg border border-[var(--c-critical-text)] bg-panel-2 px-4 py-3 text-sm text-[var(--c-critical-text)]"
          >
            {t(error)}
          </div>
        )}

        {registrationClosed && (
          <div
            data-testid="auth-registration-closed"
            role="status"
            className="mb-4 rounded-lg border border-[var(--c-warn-text)] bg-panel-2 px-4 py-3 text-sm text-[var(--c-warn-text)]"
          >
            {t("New memberships are currently closed. Existing users can still sign in.")}
          </div>
        )}

        {resetSent && (
          <div
            data-testid="auth-reset-sent"
            role="status"
            className="mb-4 rounded-lg border border-[var(--c-good-text)] bg-panel-2 px-4 py-3 text-sm text-[var(--c-good-text)]"
          >
            {t("If an account exists for that email, a reset link has been sent.")}
          </div>
        )}

        {confirmSent && (
          <div
            data-testid="auth-confirm-sent"
            role="status"
            className="mb-4 rounded-lg border border-[var(--c-good-text)] bg-panel-2 px-4 py-3 text-sm text-[var(--c-good-text)]"
          >
            {t("We sent a confirmation link to your email. Open it to finish creating your account, then sign in.")}
          </div>
        )}

        {unconfirmed && (
          <div
            data-testid="auth-unconfirmed"
            role="alert"
            className="mb-4 rounded-lg border border-[var(--c-warn)] bg-panel-2 px-4 py-3 text-sm text-text"
          >
            <p>{t("Please confirm your email address first. Check your inbox for the link we sent.")}</p>
            <Button
              type="button"
              data-testid="auth-resend"
              disabled={busy}
              onClick={resend}
              className="mt-2"
            >
              {t("Send the link again")}
            </Button>
          </div>
        )}

        {registering && (
          // Honeypot: clipped in place and out of the tab order, so only a bot fills it.
          <div aria-hidden="true" className="sr-only">
            <label htmlFor="auth-website">Website</label>
            <input
              id="auth-website"
              name="website"
              type="text"
              tabIndex={-1}
              autoComplete="off"
              value={website}
              onChange={(e) => setWebsite(e.target.value)}
            />
          </div>
        )}

        <div className="mb-4">
          <div className="mb-1 flex items-center justify-between">
            <label htmlFor="auth-email" className="text-sm font-medium text-text">
              {t("Email address")}
            </label>
            {email && (
              <span
                className={`text-xs font-medium ${
                  emailValid ? "text-[var(--c-good-text)]" : "text-[var(--c-critical-text)]"
                }`}
              >
                {t(emailValid ? "✓ Valid" : "Invalid")}
              </span>
            )}
          </div>
          <Input
            id="auth-email"
            type="email"
            required
            autoComplete="username"
            value={email}
            onChange={(e) => handleEmailChange(e.target.value)}
            placeholder="you@example.com"
            aria-invalid={Boolean(fieldError.email)}
            data-testid="auth-email-input"
            className="w-full"
          />
          {fieldError.email && (
            <p className="mt-1 text-xs text-[var(--c-critical-text)]">{t(fieldError.email)}</p>
          )}
        </div>

        {!forgetting && (
        <div className="mb-4">
          <div className="mb-1 flex items-center justify-between">
            <label htmlFor="auth-password" className="text-sm font-medium text-text">
              {t("Password")}
            </label>
            {registering && strength.label && (
              <span className="text-xs font-medium" style={{ color: strength.color }}>
                {t("Strength: {level}", { level: t(strength.label) })}
              </span>
            )}
          </div>
          <div className="flex items-center gap-2">
            <Input
              id="auth-password"
              type={showPw ? "text" : "password"}
              required
              autoComplete={registering ? "new-password" : "current-password"}
              value={password}
              onChange={(e) => handlePasswordChange(e.target.value)}
              placeholder={registering ? "Create a password" : "Enter password"}
              aria-invalid={Boolean(fieldError.password)}
              data-testid="auth-password-input"
              className={`w-full ${fieldError.password ? "border-[var(--c-critical)]" : ""}`}
            />
            <Button
              type="button"
              variant="ghost"
              onClick={() => setShowPw((v) => !v)}
              data-testid="auth-password-toggle"
              className="shrink-0 px-2.5 py-1.5 text-xs"
            >
              {showPw ? "Hide" : "Show"}
            </Button>
          </div>
          {fieldError.password && (
            <p className="mt-1 text-xs text-[var(--c-critical-text)]">{t(fieldError.password)}</p>
          )}
          {registering && password && (
            <div data-testid="auth-strength-meter" className="mt-2 h-1 overflow-hidden rounded-full bg-panel-2">
              <div
                className="h-full rounded-full transition-all"
                style={{ width: `${strength.score}%`, backgroundColor: strength.color }}
              />
            </div>
          )}
        </div>
        )}

        {mode === "login" && (
          <div className="mb-4 text-right">
            {selfServiceReset ? (
              <Button
                type="button"
                variant="link"
                data-testid="auth-forgot"
                onClick={() => switchMode("forgot")}
              >
                {t("Forgot password?")}
              </Button>
            ) : (
              <p className="text-xs text-muted" data-testid="auth-reset-unavailable">
                {t("Lost your password? Ask the operator to send you a reset link.")}
              </p>
            )}
          </div>
        )}

        {registering && (
          <div className="mb-4">
            <div className="mb-1 flex items-center justify-between">
              <label htmlFor="auth-confirm-password" className="text-sm font-medium text-text">
                {t("Confirm password")}
              </label>
              {confirmPassword && (
                <span
                  className={`text-xs font-medium ${
                    password === confirmPassword ? "text-[var(--c-good-text)]" : "text-[var(--c-critical-text)]"
                  }`}
                >
                  {t(password === confirmPassword ? "✓ Match" : "Mismatch")}
                </span>
              )}
            </div>
            <div className="flex items-center gap-2">
              <Input
                id="auth-confirm-password"
                data-testid="auth-confirm-password-input"
                type={showConfirmPw ? "text" : "password"}
                required
                autoComplete="new-password"
                value={confirmPassword}
                onChange={(e) => setConfirmPassword(e.target.value)}
                placeholder="Re-enter password"
                className="w-full"
              />
              <Button
                type="button"
                variant="ghost"
                onClick={() => setShowConfirmPw((v) => !v)}
                className="shrink-0 px-2.5 py-1.5 text-xs"
              >
                {showConfirmPw ? "Hide" : "Show"}
              </Button>
            </div>
          </div>
        )}

        {registering && (
          <div className="mb-4 rounded-lg border border-border bg-panel-2 px-4 py-3">
            <span className="text-sm font-medium text-text">{t("Password requirements:")}</span>
            <ul className="mt-2 space-y-1 text-sm">
              {checks.map((c) => (
                <li
                  key={c.id}
                  className={`flex items-center gap-2 ${c.ok ? "text-[var(--c-good-text)]" : "text-muted"}`}
                >
                  <span>{c.ok ? "✓" : "○"}</span>
                  <span>{t(c.label)}</span>
                </li>
              ))}
            </ul>
          </div>
        )}

        <Button
          type="submit"
          variant="primary"
          data-testid="auth-submit"
          disabled={busy || !canSubmit || resetSent || Boolean(confirmSent)}
          className="w-full py-1.5"
        >
          {t(busy ? "Working…" : forgetting ? "Send reset link" : registering ? "Create account" : "Sign in")}
        </Button>
        {registering && <LegalLine t={t} />}
        {phoneOffered && (
          <div className="mt-4 text-center">
            <Button variant="link" data-testid="auth-use-phone" onClick={() => { switchMode("login"); setMethod("phone"); }}>
              Use a phone code
            </Button>
          </div>
        )}
        </>
        )}
      </Card>
      </main>
    </div>
  );
}
