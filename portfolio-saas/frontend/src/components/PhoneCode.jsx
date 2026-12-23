// Proving a mobile number with a one-time code: ask for it, type it, ask again.
// Used by sign-in, by "add a phone" and by deleting a phone-only account, which
// differ only in the two calls they make.
import { useEffect, useRef, useState } from "react";
import { useT } from "../i18n.js";
import { Button, Input } from "./ui.jsx";

const CODE_LENGTH = 6;

/** Latin digits only, from Persian, Arabic or a pasted "Your code: 123456". */
export const onlyDigits = (text) =>
  String(text)
    .replace(/[۰-۹]/g, (d) => d.charCodeAt(0) - 0x06f0)
    .replace(/[٠-٩]/g, (d) => d.charCodeAt(0) - 0x0660)
    .replace(/\D/g, "");

const NATIONAL = /^(?:(?:00)?98)?0?(9\d{9})$/;
export const isMobile = (text) => NATIONAL.test(onlyDigits(text));

/** "+989121234567" as people here write it: 0912 123 4567, kept left to right. */
export function showPhone(number) {
  const m = NATIONAL.exec(onlyDigits(number || ""));
  return m ? `\u2066${m[1].replace(/(\d{3})(\d{3})(\d{4})/, "0$1 $2 $3")}\u2069` : number || "";
}

const REASONS = {
  phone_invalid: "Enter a valid Iranian mobile number.",
  phone_wait: "We already sent a code to this number. Enter it, or wait to ask for another.",
  phone_too_many_codes: "Too many codes for this number. Please try again later.",
  sms_busy: "We cannot send more codes today. Please try again tomorrow.",
  sms_failed: "The code could not be sent. Please try again.",
  code_wrong: "That code is not right. Check it and try again.",
  code_expired: "This code has expired. Ask for a new one.",
  code_too_many_tries: "Too many wrong codes. Ask for a new one.",
  account_closed: "This account is closed.",
  signup_closed: "New memberships are currently closed. Existing users can still sign in.",
  signup_daily_cap: "Sign-ups are full for today. Please try again tomorrow.",
  phone_taken: "This number already belongs to another account.",
  password_wrong: "Password is incorrect.",
};
// After these the code on screen is dead, so the field is emptied for the next.
const DEAD_CODE = new Set(["code_expired", "code_too_many_tries"]);

export function phoneErrorText(err) {
  if (REASONS[err?.reason]) return REASONS[err.reason];
  if (err?.status === 429) return "Too many attempts from this connection. Please try again later.";
  if (!err?.status || err.status >= 500) return "The service is temporarily unavailable. Please try again.";
  return err.message || "An unexpected error occurred.";
}

/** Seconds left until `until`, redrawn once a second while there are any. */
function useCountdown(until) {
  const [now, setNow] = useState(Date.now);
  const left = Math.max(0, Math.ceil((until - now) / 1000));
  const running = left > 0;
  useEffect(() => {
    setNow(Date.now());
    if (!running) return undefined;
    const timer = setInterval(() => setNow(Date.now()), 1000);
    return () => clearInterval(timer);
  }, [until, running]);
  return left;
}

/**
 * `send(phone)` asks for a code, `check(phone, code)` spends it; both may throw.
 * `number` fixes the number (it is not asked for). `ready` holds back both steps
 * until the caller's own fields, passed as `children`, are filled in. `auto`
 * submits as soon as the last digit lands; off for anything that cannot be undone.
 */
export default function PhoneCode({
  send, check, number = "", action = "Sign in", variant = "primary", ready = true, auto = true, children, testId = "phone",
}) {
  const t = useT();
  const [phone, setPhone] = useState(number);
  const [sent, setSent] = useState(false);
  const [code, setCode] = useState("");
  const [until, setUntil] = useState(0);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const left = useCountdown(until);
  const working = useRef(false);
  const codeInput = useRef(null);

  const run = async (job) => {
    if (working.current) return;
    working.current = true;
    setBusy(true);
    setError("");
    try {
      await job();
    } catch (err) {
      if (err.reason === "phone_wait") {
        setUntil(Date.now() + (err.retryAfter || 60) * 1000);
        setSent(true);
      }
      if (DEAD_CODE.has(err.reason)) setCode("");
      setError(phoneErrorText(err));
    } finally {
      working.current = false;
      setBusy(false);
    }
  };

  const ask = () =>
    run(async () => {
      const answer = await send(phone);
      setUntil(Date.now() + (answer?.resend_in || 60) * 1000);
      setCode("");
      setSent(true);
      codeInput.current?.focus();
    });

  const submitCode = (value) => run(() => check(phone, value));

  const typeCode = (event) => {
    const next = onlyDigits(event.target.value).slice(0, CODE_LENGTH);
    setCode(next);
    if (auto && ready && next.length === CODE_LENGTH && next !== code) submitCode(next);
  };

  const canSend = ready && (Boolean(number) || isMobile(phone));
  const canCheck = ready && code.length === CODE_LENGTH;

  return (
    <form
      noValidate
      data-testid={`${testId}-form`}
      onSubmit={(event) => {
        event.preventDefault();
        if (!sent && canSend) ask();
        else if (sent && canCheck) submitCode(code);
      }}
    >
      {error && (
        <div
          role="alert"
          data-testid={`${testId}-error`}
          className="mb-4 rounded-lg border border-[var(--c-critical-text)] bg-panel-2 px-4 py-3 text-sm text-[var(--c-critical-text)]"
        >
          {t(error)}
        </div>
      )}

      {!sent && !number && (
        <div className="mb-4">
          <label htmlFor={`${testId}-number`} className="mb-1 block text-sm font-medium text-text">
            {t("Mobile number")}
          </label>
          <Input
            id={`${testId}-number`}
            type="tel"
            inputMode="tel"
            autoComplete="tel"
            dir="ltr"
            value={phone}
            onChange={(event) => setPhone(event.target.value)}
            placeholder="0912 123 4567"
            data-testid={`${testId}-number`}
            className="w-full"
          />
        </div>
      )}

      {children}

      {sent && (
        <div className="mb-4">
          <p className="mb-3 text-sm text-muted" data-testid={`${testId}-sent`}>
            {t("Enter the 6-digit code we sent to {number}.", { number: showPhone(phone) })}
          </p>
          <label htmlFor={`${testId}-code`} className="mb-1 block text-sm font-medium text-text">
            {t("Code")}
          </label>
          <Input
            id={`${testId}-code`}
            ref={codeInput}
            autoFocus
            type="text"
            inputMode="numeric"
            autoComplete="one-time-code"
            dir="ltr"
            value={code}
            onChange={typeCode}
            aria-invalid={Boolean(error)}
            data-testid={`${testId}-code`}
            className="num w-full text-center text-lg tracking-[0.4em]"
          />
          <div className="mt-2 flex flex-wrap items-center justify-between gap-2 text-xs text-muted">
            {left > 0 ? (
              <span data-testid={`${testId}-countdown`}>{t("Send again in {n} seconds", { n: left })}</span>
            ) : (
              <Button variant="link" onClick={ask} disabled={busy || !ready} data-testid={`${testId}-resend`}>
                Send a new code
              </Button>
            )}
            {!number && (
              <Button
                variant="link"
                onClick={() => { setSent(false); setCode(""); setError(""); }}
                data-testid={`${testId}-change`}
              >
                Change number
              </Button>
            )}
          </div>
        </div>
      )}

      <Button
        type="submit"
        variant={sent ? variant : "primary"}
        disabled={busy || !(sent ? canCheck : canSend)}
        data-testid={`${testId}-submit`}
        className="w-full py-1.5"
      >
        {busy ? "Working…" : sent ? action : "Send code"}
      </Button>
    </form>
  );
}
