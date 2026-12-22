import { afterEach, beforeEach, expect, it, vi } from "vitest";

const reply = (status, body) => ({ ok: status < 400, status, statusText: "", headers: new Headers(), json: async () => body });
let calls;
let answers;

beforeEach(() => {
  vi.resetModules();
  localStorage.clear();
  sessionStorage.clear();
  calls = [];
  answers = { "/api/auth/demo/": () => reply(200, { access: "demo-token" }), "/api/auth/me/": () => reply(200, { is_demo: true }) };
  vi.stubGlobal("fetch", vi.fn(async (url, options = {}) => {
    calls.push([url, options.headers?.Authorization]);
    return answers[url]();
  }));
});
afterEach(() => vi.unstubAllGlobals());

it("leaves a member's own session alone, opening and closing", async () => {
  localStorage.setItem("lattice_session", "1");
  const { auth, closeDemo, isDemo, openDemo } = await import("./api.js");

  expect(await openDemo()).toEqual({ is_demo: true });
  expect(isDemo()).toBe(true);
  expect(calls.at(-1)).toEqual(["/api/auth/me/", "Bearer demo-token"]);

  closeDemo();
  expect(isDemo()).toBe(false);
  expect(auth.token).toBeNull();
  expect(localStorage.getItem("lattice_session")).toBe("1");
});

it("renews an expired token from the demo endpoint, never from the refresh cookie", async () => {
  const { api, openDemo } = await import("./api.js");
  await openDemo();
  let first = true;
  answers["/api/accounts/"] = () => {
    const refused = first;
    first = false;
    return refused ? reply(401, {}) : reply(200, []);
  };

  expect(await api("/api/accounts/")).toEqual([]);
  expect(calls.some(([url]) => url.includes("token/refresh") || url.includes("csrf"))).toBe(false);
});

it("ends, and says it was the demo, once the server turns it off", async () => {
  const { api, isDemo, openDemo, SESSION_EXPIRED_EVENT } = await import("./api.js");
  await openDemo();
  answers["/api/auth/demo/"] = () => reply(404, { detail: "The example portfolio is not available." });
  answers["/api/accounts/"] = () => reply(401, {});
  const ended = vi.fn();
  window.addEventListener(SESSION_EXPIRED_EVENT, ended, { once: true });

  await expect(api("/api/accounts/")).rejects.toThrow("Session expired");
  expect(isDemo()).toBe(false);
  expect(ended.mock.calls[0][0].detail).toEqual({ demo: true });
});
