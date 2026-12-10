import { useSyncExternalStore } from "react";

const STORAGE_KEY = "portfolio.theme";
const VALID = new Set(["dark", "light", "system"]);
const listeners = new Set();

function readStored() {
  try {
    const raw = window.localStorage.getItem(STORAGE_KEY);
    return VALID.has(raw) ? raw : "system";
  } catch {
    return "system";
  }
}

let currentMode = typeof window !== "undefined" ? readStored() : "dark";

export function resolveTheme(mode = currentMode) {
  if (mode === "dark" || mode === "light") return mode;
  if (typeof window !== "undefined" && window.matchMedia?.("(prefers-color-scheme: light)")?.matches) {
    return "light";
  }
  return "dark";
}

export function applyTheme(mode = currentMode) {
  if (typeof document === "undefined") return;
  const root = document.documentElement;
  if (mode === "dark" || mode === "light") {
    root.dataset.theme = mode;
  } else {
    delete root.dataset.theme;
  }
  const effective = resolveTheme(mode);
  const meta = document.querySelector('meta[name="theme-color"]');
  if (meta) {
    meta.setAttribute("content", effective === "light" ? "#f6f8fa" : "#0b0e14");
  }
}

export function setTheme(mode) {
  const next = VALID.has(mode) ? mode : "system";
  currentMode = next;
  try {
    if (next === "system") {
      window.localStorage.removeItem(STORAGE_KEY);
    } else {
      window.localStorage.setItem(STORAGE_KEY, next);
    }
  } catch {
    // Private mode / storage unavailable
  }
  applyTheme(next);
  listeners.forEach((fn) => fn());
}

export function toggleTheme() {
  const effective = resolveTheme(currentMode);
  setTheme(effective === "dark" ? "light" : "dark");
}

export function initTheme() {
  currentMode = typeof window !== "undefined" ? readStored() : "dark";
  applyTheme(currentMode);
}

function subscribe(fn) {
  listeners.add(fn);
  return () => listeners.delete(fn);
}

export function useTheme() {
  const mode = useSyncExternalStore(subscribe, () => currentMode, () => "dark");
  return {
    mode,
    resolved: resolveTheme(mode),
    setTheme,
    toggleTheme,
  };
}
