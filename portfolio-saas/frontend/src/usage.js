// Counts strangers without knowing who they are.
//
// The server keeps four daily totals and no identifier (`backend/perf/usage.py`),
// so it cannot tell a second visit from a second person. This browser can: it
// keeps the date it first came and what it has already been counted for, and
// reports each thing once. Nothing here leaves the device except the event name
// and, for a return, how many days ago the first visit was.
import { isNative } from "./mobile.js";

const KEY = "usage";
const DAY_MS = 86_400_000;

function mayCount() {
  // navigator.webdriver: automated browsers, including this repo's own tests.
  return !isNative && !navigator.webdriver && !navigator.globalPrivacyControl && navigator.doNotTrack !== "1";
}

function read() {
  try {
    return JSON.parse(localStorage.getItem(KEY));
  } catch {
    return null;
  }
}

// False when the browser cannot remember. Then nothing is sent either, or every
// page load would be one more stranger.
function remember(seen) {
  try {
    localStorage.setItem(KEY, JSON.stringify(seen));
    return true;
  } catch {
    return false;
  }
}

function send(body) {
  fetch(`${import.meta.env.VITE_API_URL || ""}/api/perf/usage/`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
    credentials: "omit",
    keepalive: true,
  }).catch(() => {}); // a lost count is not worth a word to anyone
}

/** Once per page load. `member`: this browser already held a session, so it is
 *  no stranger, and is marked so that signing out never makes it one. */
export function countVisit(member) {
  if (!mayCount()) return;
  const seen = read();
  if (!seen) {
    if (remember({ first: member ? 0 : Date.now() }) && !member) send({ event: "visit" });
    return;
  }
  const days = Math.floor((Date.now() - seen.first) / DAY_MS);
  if (seen.first && !seen.back && days >= 7 && days < 14 && remember({ ...seen, back: 1 })) {
    send({ event: "returned", days });
  }
}

export function countDemo() {
  const seen = mayCount() && read();
  if (seen && seen.first && !seen.demo && remember({ ...seen, demo: 1 })) send({ event: "demo" });
}
