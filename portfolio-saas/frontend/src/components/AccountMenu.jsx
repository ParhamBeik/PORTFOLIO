// The account surface. Everything a signed-in person can ask or do about their
// own account, reached from the chip that used to only print their email.
//
// Before this the app could not answer "who am I signed in as, am I an
// administrator, when does this session end, how do I change my password" —
// every one of those was decided server-side and none of it was ever shown.
// Log out was the only account action on the page.
//
// Shape: a popover for reading and for the two safe writes (name, sign-out
// everywhere), and a modal for each of the two that are not safe (password,
// deletion). A destructive action inside a menu that closes when you click
// past it is a destructive action waiting to be half-completed.
import { useEffect, useLayoutEffect, useRef, useState } from "react";
import { createPortal } from "react-dom";
import { translate, useT, useLang } from "../i18n.js";
import {
  changePassword,
  deleteAccount,
  downloadExport,
  linkPhone,
  logoutSession,
  registrationStatus,
  requestDeleteCode,
  requestPhoneLink,
  sessionExpiry,
  unlinkPhone,
  updateProfile,
} from "../api.js";
import { dateTime } from "../format.js";
import { isNative } from "../mobile.js";
import { useApi } from "../useApi.js";
import PhoneCode, { phoneErrorText, showPhone } from "./PhoneCode.jsx";
import { Badge, Button, ErrorState, Field, Input, Modal } from "./ui.jsx";

/** Staff is a real capability here — it is what puts Ops in the nav. */
function roleOf(user) {
  if (user?.role === "admin") return { label: "Admin", variant: "good", hint: "Can reach Operations" };
  return { label: "User", variant: "neutral", hint: "Standard account" };
}

const fullName = (user) =>
  [user?.first_name, user?.last_name].filter(Boolean).join(" ").trim();

/** "in 6 days" / "in 3 hours" — a session end is only useful as a distance. */
function untilLabel(iso) {
  if (!iso) return null;
  const ms = new Date(iso).getTime() - Date.now();
  if (!Number.isFinite(ms)) return null;
  if (ms <= 0) return translate("expired");
  const hours = Math.round(ms / 3600000);
  if (hours < 1) return translate("this session ends in {n} min", undefined, { n: Math.max(1, Math.round(ms / 60000)) });
  if (hours < 48) return translate("this session ends in {n}h", undefined, { n: hours });
  return translate("this session ends in {n} days", undefined, { n: Math.round(hours / 24) });
}

function Row({ label, children }) {
  const t = useT();
  return (
    <div className="flex items-baseline justify-between gap-3 py-1">
      <span className="text-xs text-muted">{t(label)}</span>
      <span className="text-xs text-text">{t(children)}</span>
    </div>
  );
}

/** One tappable line in the menu. Hover and focus look the same on purpose. */
function MenuItem({ onClick, children, danger, testId, disabled }) {
  const t = useT();
  return (
    <button
      type="button"
      onClick={onClick}
      disabled={disabled}
      data-testid={testId}
      className={`flex w-full items-center gap-2 rounded-md px-2.5 py-2 text-left text-sm transition-colors disabled:cursor-not-allowed disabled:opacity-50 ${
        danger
          ? "text-[var(--c-critical-text)] hover:bg-panel-2 focus-visible:bg-panel-2"
          : "text-text hover:bg-panel-2 focus-visible:bg-panel-2"
      }`}
    >
      {t(typeof children === "string" ? children.trim() : children)}
    </button>
  );
}

function ChangePasswordModal({ onClose, onDone }) {
  const t = useT();
  const [form, setForm] = useState({ oldPassword: "", newPassword: "", confirmPassword: "" });
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState(null);
  const set = (k) => (e) => setForm((f) => ({ ...f, [k]: e.target.value }));
  const mismatch =
    form.confirmPassword !== "" && form.newPassword !== form.confirmPassword;

  const submit = async () => {
    setBusy(true);
    setError(null);
    try {
      await changePassword(form);
      onDone("Password changed. Every other device has been signed out.");
      onClose();
    } catch (e) {
      setError(e);
    } finally {
      setBusy(false);
    }
  };

  return (
    <Modal
      title="Change password"
      subtitle="Changing it signs you out on every other device."
      onClose={onClose}
      testId="account-password-modal"
      footer={
        <div className="flex justify-end gap-2">
          <Button onClick={onClose} disabled={busy}>Cancel</Button>
          <Button
            variant="primary"
            onClick={submit}
            disabled={busy || mismatch || !form.oldPassword || !form.newPassword || !form.confirmPassword}
            data-testid="account-password-submit"
          >
            {busy ? "Saving…" : "Change password"}
          </Button>
        </div>
      }
    >
      <div className="space-y-3">
        <Input
          label="Current password"
          type="password"
          autoComplete="current-password"
          placeholder="Current password"
          className="w-full"
          value={form.oldPassword}
          onChange={set("oldPassword")}
          data-testid="account-password-current"
        />
        <Input
          label="New password"
          type="password"
          autoComplete="new-password"
          placeholder="New password"
          className="w-full"
          value={form.newPassword}
          onChange={set("newPassword")}
          data-testid="account-password-new"
        />
        <Input
          label="Confirm new password"
          type="password"
          autoComplete="new-password"
          placeholder="Repeat the new password"
          className="w-full"
          value={form.confirmPassword}
          onChange={set("confirmPassword")}
          data-testid="account-password-confirm"
        />
        {mismatch && (
          <p className="text-xs text-[var(--c-critical-text)]" data-testid="account-password-mismatch">
            {t("The two new passwords do not match.")}
          </p>
        )}
        {error && <ErrorState error={error} testId="account-password-error" />}
      </div>
    </Modal>
  );
}

/** Add, change or remove the number. Only for members with an email address:
 *  for the others the number is the account. */
function PhoneModal({ user, onClose, onDone }) {
  const t = useT();
  const [password, setPassword] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

  const finish = (updated, message) => {
    onDone(updated, message);
    onClose();
  };

  const remove = async () => {
    setBusy(true);
    setError("");
    try {
      finish(await unlinkPhone(password), "Phone number removed.");
    } catch (e) {
      setError(phoneErrorText(e));
      setBusy(false);
    }
  };

  return (
    <Modal
      title={user.phone ? "Change phone number" : "Add a phone number"}
      subtitle="You can then sign in with a code sent to this number. Your email and password keep working."
      onClose={onClose}
      testId="account-phone-modal"
    >
      <PhoneCode
        testId="account-phone"
        action="Save number"
        ready={Boolean(password)}
        send={(phone) => requestPhoneLink(phone, password)}
        check={async (phone, code) => finish(await linkPhone(phone, code), "Phone number saved.")}
      >
        <div className="mb-4">
          <label htmlFor="account-phone-password" className="mb-1 block text-sm font-medium text-text">
            {t("Your password")}
          </label>
          <Input
            id="account-phone-password"
            type="password"
            autoComplete="current-password"
            className="w-full"
            value={password}
            onChange={(e) => setPassword(e.target.value)}
            data-testid="account-phone-password"
          />
        </div>
      </PhoneCode>
      {user.phone && (
        <div className="mt-4 border-t border-border pt-4">
          <p className="mb-2 text-sm text-muted">
            {t("Lost {number}, or gave it up? Remove it so nobody else can sign in with it.", { number: showPhone(user.phone) })}
          </p>
          <Button variant="danger" onClick={remove} disabled={busy || !password} data-testid="account-phone-remove">
            Remove number
          </Button>
          {error && (
            <p role="alert" className="mt-2 text-xs text-[var(--c-critical-text)]" data-testid="account-phone-remove-error">
              {t(error)}
            </p>
          )}
        </div>
      )}
    </Modal>
  );
}

function DeleteAccountModal({ user, onClose, onDeleted }) {
  const t = useT();
  // The word in the reader's language: no switching keyboards to confirm.
  const word = t("DELETE");
  // No email means no password either: a code to the number stands in for it.
  const phoneOnly = !user.email && Boolean(user.phone);
  const [password, setPassword] = useState("");
  const [confirmation, setConfirmation] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState(null);

  const submit = async () => {
    setBusy(true);
    setError(null);
    try {
      await deleteAccount(password);
      onDeleted();
    } catch (e) {
      setError(e);
      setBusy(false);
    }
  };

  return (
    <Modal
      title="Delete this account"
      subtitle="Every portfolio, holding and ledger entry goes with it. This cannot be undone."
      onClose={onClose}
      testId="account-delete-modal"
      footer={
        <div className="flex justify-end gap-2">
          <Button onClick={onClose} disabled={busy}>Keep my account</Button>
          {!phoneOnly && <Button
            variant="danger"
            onClick={submit}
            // The server checks both of these too; requiring them here is what
            // keeps the button from being clickable by accident.
            disabled={busy || confirmation.trim() !== word || !password}
            data-testid="account-delete-submit"
          >
            {busy ? "Deleting…" : "Delete permanently"}
          </Button>}
        </div>
      }
    >
      <div className="space-y-3">
        <p className="text-sm text-muted">
          {t("Download your data first if you want to keep it — once this is done there is nothing left to export.")}
        </p>
        {!phoneOnly && <Input
          label="Your password"
          type="password"
          autoComplete="current-password"
          placeholder="Your password"
          className="w-full"
          value={password}
          onChange={(e) => setPassword(e.target.value)}
          data-testid="account-delete-password"
        />}
        <Field label={t("Type {word} to confirm", { word })}>
          <Input
            label={t("Type {word} to confirm", { word })}
            placeholder={word}
            className="w-full"
            value={confirmation}
            onChange={(e) => setConfirmation(e.target.value)}
            data-testid="account-delete-confirm"
          />
        </Field>
        {phoneOnly && (
          <PhoneCode
            testId="account-delete-phone"
            number={user.phone}
            action="Delete permanently"
            variant="danger"
            auto={false}
            ready={confirmation.trim() === word}
            send={requestDeleteCode}
            check={async (_, code) => { await deleteAccount({ code }); onDeleted(); }}
          />
        )}
        {error && <ErrorState error={error} testId="account-delete-error" />}
      </div>
    </Modal>
  );
}

export default function AccountMenu({
  user,
  onLogout,
  onUserChange,
  triggerClass = "hidden md:flex",
  // The drawer scrolls, so it clips on the x axis too: a fixed-width panel
  // anchored to the trigger's right edge spilled 36px past the drawer and lost
  // the first characters of every label ("mber since", "hange password"). There
  // the panel should simply be as wide as the drawer, so say so at the call
  // site rather than guessing from a measurement inside a clipped box.
  panelFill = false,
  testId = "user-email",
}) {
  const t = useT();
  const lang = useLang();
  // The contact address lives in the environment, sent on the public status route.
  const status = useApi(registrationStatus, []);
  const [open, setOpen] = useState(false);
  const [modal, setModal] = useState(null);
  const [notice, setNotice] = useState("");
  const [error, setError] = useState(null);
  const [busy, setBusy] = useState(false);
  const [name, setName] = useState({
    firstName: user?.first_name || "",
    lastName: user?.last_name || "",
  });
  const wrap = useRef(null);
  const [alignLeft, setAlignLeft] = useState(false);

  // The panel hangs off the right edge of its trigger, which puts it off the
  // left edge of the window whenever the trigger sits near it. That is not an
  // edge case: between `lg` and roughly 1500px the header wraps the account
  // chip onto a second row at x=24, and a 320px panel anchored to its right
  // edge then starts at -85 -- half the menu, including every label, unreadable
  // and unclickable. Flip the anchor when there is no room, rather than picking
  // one side and hoping.
  useLayoutEffect(() => {
    if (!open) return;
    const trigger = wrap.current?.firstElementChild;
    const panel = wrap.current?.querySelector('[role="dialog"]');
    if (!trigger || !panel) return;
    setAlignLeft(trigger.getBoundingClientRect().right < panel.offsetWidth);
  }, [open, panelFill]);

  // Close on Escape or on a click that lands outside. Both listeners are only
  // mounted while the menu is open, so a closed menu costs the page nothing.
  useEffect(() => {
    if (!open || panelFill) return undefined;
    const onKey = (e) => {
      if (e.key === "Escape" && !modal) setOpen(false);
    };
    const onDown = (e) => {
      if (!modal && wrap.current && !wrap.current.contains(e.target)) setOpen(false);
    };
    document.addEventListener("keydown", onKey);
    document.addEventListener("mousedown", onDown);
    return () => {
      document.removeEventListener("keydown", onKey);
      document.removeEventListener("mousedown", onDown);
    };
  }, [open, panelFill, modal]);

  const role = roleOf(user);
  // What this person signs in with: the address, or the number when that is all.
  const signsInWith = user?.email || showPhone(user?.phone);
  const initial = (user?.email || fullName(user) || "?").charAt(0).toUpperCase();
  const displayName = fullName(user) || signsInWith;
  const expires = untilLabel(sessionExpiry.value);
  const nameChanged =
    name.firstName !== (user?.first_name || "") ||
    name.lastName !== (user?.last_name || "");

  const run = async (fn, message) => {
    setBusy(true);
    setError(null);
    try {
      const result = await fn();
      if (message) setNotice(message);
      return result;
    } catch (e) {
      setError(e);
      return null;
    } finally {
      setBusy(false);
    }
  };

  const saveName = async () => {
    const updated = await run(() => updateProfile(name), "Name saved.");
    if (updated) onUserChange?.(updated);
  };

  const signOutEverywhere = async () => {
    // `logoutSession(true)` blacklists every refresh token this user holds,
    // including the one in this tab, so there is no signed-in state left to
    // return to — hence the same exit as a plain log out.
    try {
      await logoutSession(true);
    } finally {
      onLogout();
    }
  };

  const contact = status.data?.contact_email || "";

  return (
    <div className="relative" ref={wrap}>
      <button
        type="button"
        onClick={() => setOpen((v) => !v)}
        aria-haspopup="dialog"
        aria-expanded={open}
        aria-label={t("Account")}
        data-testid={testId}
        className={`app-user-chip cursor-pointer transition-all ${triggerClass} ${
          open
            ? "border-accent/60 bg-accent/10"
            : "hover:border-accent/40 hover:bg-accent/5"
        }`}
      >
        <span className="app-user-avatar" aria-hidden="true">{initial}</span>
        {/* In the header the avatar says whose account it is; the address
            costs the nav rail its single row until there is room for both. */}
        <span className={`max-w-[11rem] truncate text-sm text-muted ${panelFill ? "" : "hidden 2xl:inline"}`}>{signsInWith}</span>
        <svg
          width="12" height="12" viewBox="0 0 12 12" aria-hidden="true"
          className={`shrink-0 text-muted transition-transform ${open ? "rotate-180" : ""}`}
        >
          <path d="M2 4.5L6 8.5L10 4.5" stroke="currentColor" strokeWidth="1.5" fill="none" strokeLinecap="round" />
        </svg>
      </button>

      {open && (
        <div
          role={panelFill ? undefined : "dialog"}
          aria-label={panelFill ? undefined : translate("Account", lang)}
          data-testid="account-menu"
          className={
            panelFill
              ? "mt-2 rounded-xl border border-border bg-panel-2 p-3"
              : `absolute z-40 mt-2 w-80 rounded-xl border border-border bg-panel p-3 shadow-2xl ${alignLeft ? "left-0 origin-top-left" : "right-0 origin-top-right"}`
          }
        >
          <div className="flex items-center gap-3 border-b border-border pb-3">
            <span className="app-user-avatar !h-10 !w-10 !text-base" aria-hidden="true">{initial}</span>
            <div className="min-w-0">
              <p className="truncate text-sm font-semibold text-text">{displayName}</p>
              <p className="truncate text-xs text-muted">{signsInWith}</p>
            </div>
            <span className="ml-auto">
              <Badge variant={role.variant} title={role.hint} testId="account-role">
                {role.label}
              </Badge>
            </span>
          </div>

          <div className="border-b border-border py-2">
            <Row label="Member since">{user.date_joined ? dateTime(user.date_joined) : "—"}</Row>
            {user.email && user.phone && <Row label="Phone number">{showPhone(user.phone)}</Row>}
            <Row label="Signed in">{expires || "active"}</Row>
            <Row label="Operations">{user.role === "admin" ? "Available" : "Not available"}</Row>
          </div>

          <div className="border-b border-border py-3">
            <p className="mb-2 text-xs text-muted">{translate("Your name, as it appears here", lang)}</p>
            <div className="flex gap-2">
              <Input
                label="First name"
                placeholder="First"
                className="w-1/2"
                value={name.firstName}
                onChange={(e) => setName((n) => ({ ...n, firstName: e.target.value }))}
                data-testid="account-first-name"
              />
              <Input
                label="Last name"
                placeholder="Last"
                className="w-1/2"
                value={name.lastName}
                onChange={(e) => setName((n) => ({ ...n, lastName: e.target.value }))}
                data-testid="account-last-name"
              />
            </div>
            <div className="mt-2 flex justify-end">
              <Button
                variant="success"
                disabled={!nameChanged || busy}
                onClick={saveName}
                data-testid="account-save-name"
              >
                Save
              </Button>
            </div>
          </div>

          <div className="py-1">
            {signsInWith !== showPhone(user.phone) && (
              <MenuItem onClick={() => setModal("password")} testId="account-change-password">
                Change password
              </MenuItem>
            )}
            {status.data?.phone_sign_in && user.email && (
              <MenuItem onClick={() => setModal("phone")} testId="account-phone">
                {user.phone ? "Change phone number" : "Add a phone number"}
              </MenuItem>
            )}
            <MenuItem onClick={signOutEverywhere} disabled={busy} testId="account-logout-all">
              Sign out on every device
            </MenuItem>
            <MenuItem
              onClick={() => run(downloadExport, isNative ? "Export ready to share." : "Export downloaded.")}
              disabled={busy}
              testId="account-export"
            >
              Download my data
            </MenuItem>
            {/* A plain email to the contact address: nothing stored, no form.
                Hidden until CONTACT_EMAIL is set on the server. */}
            {contact && (
              <MenuItem
                onClick={() => { window.location.href = `mailto:${contact}?subject=${encodeURIComponent("Portfolio feedback")}`; }}
                testId="account-feedback"
              >
                Send feedback
              </MenuItem>
            )}
            <MenuItem onClick={() => run(() => logoutSession().then(onLogout))} testId="account-logout">
              Log out
            </MenuItem>
            <MenuItem onClick={() => setModal("delete")} danger testId="account-delete">
              Delete account
            </MenuItem>
          </div>

          {notice && (
            <p className="mt-2 text-xs text-[var(--c-good-text)]" data-testid="account-notice">{t(notice)}</p>
          )}
          {error && (
            <div className="mt-2">
              <ErrorState error={error} testId="account-error" />
            </div>
          )}
        </div>
      )}

      {/* On <body>, not here: the header's blur makes it the box every fixed
          child is laid out in, which cut these dialogs down to the header. */}
      {modal && createPortal(
        <>
          {modal === "password" && (
            <ChangePasswordModal onClose={() => setModal(null)} onDone={setNotice} />
          )}
          {modal === "phone" && (
            <PhoneModal
              user={user}
              onClose={() => setModal(null)}
              onDone={(updated, message) => { onUserChange?.(updated); setNotice(message); }}
            />
          )}
          {modal === "delete" && (
            <DeleteAccountModal user={user} onClose={() => setModal(null)} onDeleted={onLogout} />
          )}
        </>,
        document.body
      )}
    </div>
  );
}
