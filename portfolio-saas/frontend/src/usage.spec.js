import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { countDemo, countVisit } from "./usage.js";

const DAY = 86_400_000;
let sent;

beforeEach(() => {
  localStorage.clear();
  sent = [];
  vi.useFakeTimers({ now: new Date("2026-12-01T10:00:00Z"), toFake: ["Date"] });
  vi.stubGlobal("fetch", vi.fn(async (url, options) => { sent.push([JSON.parse(options.body), options.credentials]); }));
});
afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});
const later = (days) => vi.setSystemTime(Date.now() + days * DAY);
const events = () => sent.map(([body]) => body);

it("counts a stranger once, the example once, and a return once in week two", () => {
  countVisit(false);
  countVisit(false);
  countDemo();
  countDemo();
  later(3);
  countVisit(false);
  expect(events()).toEqual([{ event: "visit" }, { event: "demo" }]);

  later(6);
  countVisit(true); // signed up since: still the same browser
  countVisit(true);
  expect(events().slice(2)).toEqual([{ event: "returned", days: 9 }]);
  expect(sent.every(([, credentials]) => credentials === "omit")).toBe(true);
});

it("does not count a return after week two", () => {
  countVisit(false);
  later(14);
  countVisit(false);
  expect(events()).toEqual([{ event: "visit" }]);
});

it("never counts a browser that already held a session, even once signed out", () => {
  countVisit(true);
  later(8);
  countVisit(false);
  countDemo();
  expect(sent).toEqual([]);
});

it.each([["globalPrivacyControl", true], ["doNotTrack", "1"], ["webdriver", true]])("respects navigator.%s", (name, value) => {
  Object.defineProperty(navigator, name, { value, configurable: true });
  countVisit(false);
  delete navigator[name];
  expect(sent).toEqual([]);
  expect(localStorage.getItem("usage")).toBeNull();
});

it("sends nothing when the browser cannot remember", () => {
  vi.spyOn(Storage.prototype, "setItem").mockImplementation(() => { throw new Error("blocked"); });
  countVisit(false);
  expect(sent).toEqual([]);
});
