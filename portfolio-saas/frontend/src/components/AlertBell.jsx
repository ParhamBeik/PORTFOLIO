import { useEffect } from "react";
import { NavLink } from "react-router-dom";
import { alertUnread } from "../api.js";
import { useT } from "../i18n.js";
import { useApi } from "../useApi.js";

const READ_EVENT = "alerts-read";
const MOST = 99;

/** The Alerts page calls this after marking messages read or deleting an alert. */
export const refreshBell = () => window.dispatchEvent(new Event(READ_EVENT));

/** The way to Alerts from every page, with how many messages are unread. */
export default function AlertBell() {
  const t = useT();
  const { data, reload } = useApi(() => alertUnread(), [], { pollMs: 60000 });
  useEffect(() => {
    window.addEventListener(READ_EVENT, reload);
    return () => window.removeEventListener(READ_EVENT, reload);
  }, [reload]);

  const unread = data?.unread || 0;
  return (
    <NavLink
      to="/alerts"
      data-testid="alert-bell"
      aria-label={unread ? t("Alerts, {n} unread", { n: unread }) : t("Alerts")}
      className="relative inline-flex size-10 shrink-0 items-center justify-center rounded-md border border-border bg-panel-2 text-text hover:bg-border"
    >
      <svg width="20" height="20" viewBox="0 0 20 20" fill="none" aria-hidden="true">
        <path d="M5 8.5a5 5 0 0 1 10 0c0 4 1.5 5 1.5 5h-13S5 12.5 5 8.5ZM8.25 16a2 2 0 0 0 3.5 0" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round" strokeLinejoin="round" />
      </svg>
      {unread > 0 && (
        <span
          aria-hidden="true"
          data-testid="alert-bell-count"
          className="absolute -end-1.5 -top-1.5 min-w-5 rounded-full bg-[var(--c-accent-fill)] px-1 text-center text-xs leading-5 font-semibold text-white"
        >
          {unread > MOST ? t("{n}+", { n: MOST }) : t("{n}", { n: unread })}
        </span>
      )}
    </NavLink>
  );
}
