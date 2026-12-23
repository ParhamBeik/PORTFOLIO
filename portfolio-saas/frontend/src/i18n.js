import { useSyncExternalStore } from "react";
import PUBLIC_FA from "./i18n.fa.public.js";

/**
 * Persian (RTL) and English. English text is the key: a string with no
 * Persian entry renders in English rather than as a blank or a key name, so a
 * new screen is never broken by a missing translation, only untranslated.
 *
 * A tiny external store rather than a context provider: the language changes
 * rarely, every primitive reads it, and the choice must also set `dir` on the
 * document, which no React tree owns.
 */
const KEY = "lang";
const listeners = new Set();

function initial() {
  // Not a browser (the node test runner): there is no reader to choose for.
  if (typeof document === "undefined") return "en";
  try {
    const saved = localStorage.getItem(KEY);
    if (saved === "fa" || saved === "en") return saved;
    // Persian first. The exception is a browser that already held a session
    // (api.js SESSION_HINT) before this default existed: it was following the
    // browser's language, and a member's screens must not change language on
    // their own. Written down so the answer stays the same on the next visit.
    const member = localStorage.getItem("lattice_session") === "1";
    const first = member && !(navigator.language || "").toLowerCase().startsWith("fa") ? "en" : "fa";
    localStorage.setItem(KEY, first);
    return first;
  } catch {
    return "fa"; // storage blocked
  }
}

let lang = initial();

function apply() {
  if (typeof document === "undefined") return;
  document.documentElement.lang = lang;
  document.documentElement.dir = lang === "fa" ? "rtl" : "ltr";
}
apply();

// The app's own Persian is a quarter of the script a stranger would download,
// so it is fetched when a page that needs it opens (`App.jsx`) or when someone
// switches to Persian. Until then only the public page's words are here.
let FA = PUBLIC_FA;
let version = 0;
let loading = null;

const changed = () => {
  version += 1;
  listeners.forEach((fn) => fn());
};

/** Resolves once every Persian string is available. Never rejects: a failed
 *  download leaves English text, which beats a page that will not open. */
export function loadDictionary() {
  loading ||= import("./i18n.fa.js").then(
    (m) => {
      FA = { ...PUBLIC_FA, ...m.default };
      changed();
    },
    () => { loading = null; }
  );
  return loading;
}

/** What a page must wait for before it can be drawn in the current language. */
export const languageReady = () => (lang === "fa" ? loadDictionary() : Promise.resolve());

function switchTo(next) {
  lang = next;
  try {
    localStorage.setItem(KEY, next);
  } catch {
    /* not persisted, still applied */
  }
  apply();
  changed();
}

export function setLang(next) {
  if (next === lang) return;
  // Words first, then the switch: charts and memoised labels are rebuilt once,
  // when the language changes, so they must find every word already there.
  if (next === "fa" && FA === PUBLIC_FA) loadDictionary().then(() => switchTo(next));
  else switchTo(next);
}

const subscribe = (fn) => {
  listeners.add(fn);
  return () => listeners.delete(fn);
};

export function useLang() {
  // The version, not the language: new words must redraw the page too.
  useSyncExternalStore(subscribe, () => version, () => version);
  return lang;
}

/**
 * Translate an English UI string; anything that is not a string passes through.
 *
 * `vars` fills `{name}` placeholders AFTER the lookup, so a sentence with a
 * number in it is one dictionary entry ("{n} of {total} prices aren't live")
 * rather than a sentence glued from fragments, which no translation survives:
 * Persian puts the number and the verb in different places.
 */
export function translate(text, to = lang, vars) {
  if (typeof text !== "string") return text;
  const out = (to === "fa" ? FA[text] : undefined) ?? text.replace(CONTEXT, "");
  return vars ? out.replace(/\{(\w+)\}/g, (m, k) => (k in vars ? fill(vars[k], to) : m)) : out;
}

// "Amount|quantity": one English word that Persian says two ways. The part
// after "|" only picks the dictionary entry and is never shown.
const CONTEXT = /\|.*$/s;

// A count dropped into a Persian sentence takes Persian digits ("مرحله ۱ از ۵",
// not "مرحله 1 از 5"). Only numbers: a string var is already formatted text,
// such as a Jalali date or an amount with separators, and is left as written.
const fill = (v, to) => (typeof v === "number" ? localDigits(String(v), to) : String(v));

/**
 * Digits, separators and the percent sign of the reader's language: "1,234.5%"
 * is "۱٬۲۳۴٫۵٪" in Persian. For text on screen only; never for a value a form
 * will read back. Every formatter in `format.js` ends here.
 */
export const localDigits = (text, to = lang) =>
  to !== "fa" || typeof text !== "string"
    ? text
    : text
      .replace(/(\d),(?=\d)/g, "$1٬")
      .replace(/(\d)\.(?=\d)/g, "$1٫")
      .replace(/(\d)%/g, "$1٪")
      .replace(/\d/g, (d) => "۰۱۲۳۴۵۶۷۸۹"[d]);

/** The current language, for formatters that are not components. */
export const currentLang = () => lang;

/** Hook form: re-renders the caller when the language changes. */
export function useT() {
  const current = useLang();
  return (text, vars) => translate(text, current, vars);
}
