import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";

vi.mock("./api.js", () => ({
  SESSION_EXPIRED_EVENT: "session-expired",
  auth: { tokens: null },
  closeDemo: vi.fn(),
  isDemo: vi.fn(() => false),
  mayHaveSession: vi.fn(() => false),
  me: vi.fn(),
  openDemo: vi.fn(async () => ({ id: 9, email: "demo@example.invalid", is_demo: true })),
  registrationStatus: vi.fn(),
  restoreSession: vi.fn(async () => null),
}));
vi.mock("./SignedIn.jsx", () => ({
  default: ({ user, onLogout }) => <button data-testid="signed-in" onClick={onLogout}>{user.email}</button>,
}));

const { default: App } = await import("./App.jsx");
const api = await import("./api.js");

beforeEach(() => window.history.pushState({}, "", "/"));
afterEach(cleanup);

it("offers the example only when the server says it is open, and comes back to the public page", async () => {
  api.registrationStatus.mockResolvedValue({ registration_open: false, demo_open: true });
  render(<App />);

  fireEvent.click(await screen.findByTestId("landing-demo"));
  const app = await screen.findByTestId("signed-in");
  expect(app).toHaveTextContent("demo@example.invalid");

  api.isDemo.mockReturnValue(true);
  fireEvent.click(app);
  api.isDemo.mockReturnValue(false);
  expect(api.closeDemo).toHaveBeenCalled();
  expect(await screen.findByTestId("landing")).toBeInTheDocument();
});

it("says so when the example cannot be opened, and stays on the public page", async () => {
  api.registrationStatus.mockResolvedValue({ registration_open: false, demo_open: true });
  api.openDemo.mockRejectedValueOnce(new Error("The example portfolio is not available."));
  render(<App />);

  fireEvent.click(await screen.findByTestId("landing-demo"));
  expect(await screen.findByTestId("landing-demo-error")).toBeInTheDocument();
  expect(screen.getByTestId("landing-demo")).toBeEnabled();
});

it("shows no example button while the server keeps it off", async () => {
  api.registrationStatus.mockResolvedValue({ registration_open: false, demo_open: false });
  render(<App />);

  await waitFor(() => expect(screen.getByTestId("landing-registration")).toHaveTextContent("closed"));
  expect(screen.queryByTestId("landing-demo")).toBeNull();
});
