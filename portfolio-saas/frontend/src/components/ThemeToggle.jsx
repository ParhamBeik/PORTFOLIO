import { useT } from "../i18n.js";
import { useTheme } from "../theme.js";

function SunIcon() {
  return (
    <svg width="16" height="16" viewBox="0 0 20 20" fill="none" aria-hidden="true">
      <circle cx="10" cy="10" r="3.75" stroke="currentColor" strokeWidth="1.6" />
      <path
        d="M10 2.5v2M10 15.5v2M2.5 10h2M15.5 10h2M4.7 4.7l1.4 1.4M13.9 13.9l1.4 1.4M15.3 4.7l-1.4 1.4M6.1 13.9l-1.4 1.4"
        stroke="currentColor"
        strokeWidth="1.6"
        strokeLinecap="round"
      />
    </svg>
  );
}

function MoonIcon() {
  return (
    <svg width="16" height="16" viewBox="0 0 20 20" fill="none" aria-hidden="true">
      <path
        d="M15.6 12.6A6.5 6.5 0 0 1 7.4 4.4a6.75 6.75 0 1 0 8.2 8.2Z"
        stroke="currentColor"
        strokeWidth="1.6"
        strokeLinejoin="round"
      />
    </svg>
  );
}

/** Dark / light switch. Defaults to OS preference until toggled. */
export default function ThemeToggle() {
  const t = useT();
  const { resolved, toggleTheme } = useTheme();
  const toLight = resolved === "dark";
  return (
    <button
      type="button"
      onClick={toggleTheme}
      data-testid="theme-toggle"
      aria-label={t(toLight ? "Switch to light mode" : "Switch to dark mode")}
      title={t(toLight ? "Switch to light mode" : "Switch to dark mode")}
      className="app-header-btn inline-flex items-center justify-center rounded-md border border-border bg-panel-2 px-2.5 py-1.5 text-sm font-medium text-text"
    >
      {toLight ? <SunIcon /> : <MoonIcon />}
    </button>
  );
}
