import { cleanup, render, screen, waitFor } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";

vi.mock("./api.js", () => ({
  SESSION_EXPIRED_EVENT: "session-expired",
  auth: { tokens: null },
  confirmPasswordReset: vi.fn(),
  isDemo: vi.fn(() => false),
  login: vi.fn(),
  mayHaveSession: vi.fn(() => true),
  me: vi.fn(async () => ({ id: 1, email: "member@example.com" })),
  register: vi.fn(),
  registrationStatus: vi.fn(async () => ({ registration_open: true, self_service_reset: true })),
  requestPasswordReset: vi.fn(),
  restoreSession: vi.fn(async () => "access-token"),
  sessionExpiry: { set: vi.fn() },
}));

const { default: App } = await import("./App.jsx");
const api = await import("./api.js");

afterEach(() => {
  cleanup();
  api.mayHaveSession.mockReset();
  api.mayHaveSession.mockReturnValue(true);
  api.restoreSession.mockReset();
  api.restoreSession.mockResolvedValue("access-token");
  api.registrationStatus.mockReset();
  api.registrationStatus.mockResolvedValue({ registration_open: true, self_service_reset: true });
});

it("keeps an emailed reset link reachable when a session already exists", async () => {
  window.history.pushState({}, "", "/reset-password?uid=MQ&token=token");
  render(<App />);
  expect(await screen.findByTestId("reset-card")).toBeInTheDocument();
  await waitFor(() => expect(document.title).toBe("Reset password — Holdings"));
});

it("opens create-account mode for a signed-out /signup deep link", async () => {
  api.restoreSession.mockResolvedValueOnce(null);
  window.history.pushState({}, "", "/signup");

  render(<App />);

  expect(await screen.findByTestId("auth-toggle-register")).toHaveAttribute(
    "aria-selected",
    "true"
  );
  await waitFor(() => expect(document.title).toBe("Create account — Holdings"));
});

it("sends a signed-out protected deep link to login with its return path", async () => {
  api.restoreSession.mockResolvedValueOnce(null);
  window.history.pushState({}, "", "/ledger?range=90#entry-7");

  render(<App />);

  await screen.findByTestId("auth-card");
  expect(window.location.pathname).toBe("/login");
  expect(new URLSearchParams(window.location.search).get("next")).toBe(
    "/ledger?range=90#entry-7"
  );
});

it("shows a stranger the public page without waiting for any request", async () => {
  api.mayHaveSession.mockReturnValue(false);
  api.restoreSession.mockReturnValue(new Promise(() => {}));
  api.registrationStatus.mockReturnValue(new Promise(() => {}));
  window.history.pushState({}, "", "/");

  render(<App />);

  // Synchronous on purpose: `getBy`, not `findBy`.
  expect(screen.getByTestId("landing")).toBeInTheDocument();
  expect(screen.getByTestId("landing-signin")).toHaveAttribute("href", "/login");
  // Nobody has said sign-up is open, so it is not offered.
  expect(screen.queryByTestId("landing-signup")).toBeNull();
});

it("says sign-up is closed instead of offering a button that fails", async () => {
  api.mayHaveSession.mockReturnValue(false);
  api.restoreSession.mockResolvedValue(null);
  api.registrationStatus.mockResolvedValue({ registration_open: false });
  window.history.pushState({}, "", "/");

  render(<App />);

  await waitFor(() => expect(screen.getByTestId("landing-registration")).toHaveTextContent("New accounts are closed for now."));
  expect(screen.queryByTestId("landing-signup")).toBeNull();
});

it("offers sign-up once the server says it is open", async () => {
  api.mayHaveSession.mockReturnValue(false);
  api.restoreSession.mockResolvedValue(null);
  window.history.pushState({}, "", "/");

  render(<App />);

  expect(await screen.findByTestId("landing-signup")).toHaveAttribute("href", "/signup");
});
