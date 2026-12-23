/**
 * The small-screen menu, as an overlay.
 *
 * The header renders its links twice — inline above `lg`, in the drawer below
 * it — and two copies of one component is how duplicate test ids and dead
 * click targets get made. So the assertions here are about exactly that: the
 * canonical `nav-activity` belongs to the inline rail, the drawer's copy is
 * suffixed, and the drawer does not exist in the DOM until it is opened.
 *
 * The scroll lock is asserted too. A drawer that leaves `body` scrollable lets
 * the page slide around behind it, which on a phone is indistinguishable from
 * the inline panel this replaced.
 */
import { render, screen, cleanup, fireEvent, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

vi.mock("../api.js", () => ({
  alertUnread: vi.fn(() => Promise.resolve({ unread: 3 })),
  changePassword: vi.fn(),
  deleteAccount: vi.fn(),
  downloadExport: vi.fn(),
  logoutSession: vi.fn(),
  registrationStatus: vi.fn(() => Promise.resolve({ contact_email: "hello@example.com" })),
  sessionExpiry: { value: null },
  updateProfile: vi.fn(),
  valuation: vi.fn(),
  valuationChanges: vi.fn(),
}));

const PORTFOLIO = {
  accounts: [{ id: 1, name: "Family" }],
  activeId: null,
  setActive: vi.fn(),
  basis: "nominal_toman",
  setBasis: vi.fn(),
  error: null,
  reload: vi.fn(),
};

vi.mock("./PortfolioContext.jsx", () => ({
  usePortfolio: () => PORTFOLIO,
}));

const { default: Shell } = await import("./Shell.jsx");
const api = await import("../api.js");

const USER = { email: "someone@example.com", role: "user" };

const totals = { toman: "7773780000", usd: "65601.52", eur: "55966.74" };
const day = (effect, change) => ({ totals: { day: { effect, change, missing: [] } } });

beforeEach(() => {
  api.valuation.mockResolvedValue({ totals });
  api.valuationChanges.mockResolvedValue(day(-1340938, -0.00017));
});

const mount = (path = "/", user = USER) =>
  render(
    <MemoryRouter initialEntries={[path]}>
      <Shell user={user} onLogout={() => {}} onUserChange={() => {}} />
    </MemoryRouter>
  );

afterEach(() => {
  cleanup();
  vi.clearAllMocks();
});

describe("Shell header", () => {
  it("keeps the scope controls on screen at every width", () => {
    mount();
    // Never inside the menu: without them a phone reads a whole screen of
    // figures without ever saying whose money it was, or in what.
    expect(screen.getByTestId("scope-account")).toBeInTheDocument();
    expect(screen.getByTestId("scope-basis")).toBeInTheDocument();
  });

  it("gives the inline rail the canonical nav ids", () => {
    mount();
    const activity = screen.getByTestId("nav-activity");
    expect(activity).toBeInTheDocument();
    // Exactly one, or a click resolves to whichever copy the DOM happens to
    // hold — and the other copy is hidden and unclickable.
    expect(screen.queryAllByTestId("nav-activity")).toHaveLength(1);
  });
});

describe("Worth bar", () => {
  it("shows the total in three currencies and today's change", async () => {
    mount();
    expect(await screen.findByText("7,773,780,000")).toBe(screen.getByTestId("worth-toman").firstChild);
    expect(screen.getByTestId("worth-usd")).toHaveTextContent("$65,602");
    expect(screen.getByTestId("worth-eur")).toHaveTextContent("€55,967");
    await waitFor(() => expect(screen.getByTestId("worth-today")).toHaveTextContent("-1,340,938"));
    expect(screen.getByTestId("worth-today")).toHaveTextContent("-0.02%");
  });

  it("says a rate is missing instead of showing a zero", async () => {
    api.valuation.mockResolvedValue({ totals: { ...totals, eur: null } });
    api.valuationChanges.mockResolvedValue(day(null, null));
    mount();
    await screen.findByText("7,773,780,000");
    expect(screen.getByTestId("worth-eur")).toHaveTextContent("—");
    expect(screen.getByTestId("worth-bar")).toHaveTextContent("no rate");
    expect(screen.getByTestId("worth-today")).toHaveTextContent("—");
  });

  it("never shows the last portfolio's total under the next one's name", async () => {
    const view = mount();
    await screen.findByText("7,773,780,000");
    api.valuation.mockReturnValue(new Promise(() => {}));
    PORTFOLIO.activeId = 1;
    try {
      view.rerender(<MemoryRouter><Shell user={{ ...USER }} onLogout={() => {}} onUserChange={() => {}} /></MemoryRouter>);
      expect(screen.getByTestId("worth-toman")).toHaveTextContent("—");
    } finally {
      PORTFOLIO.activeId = null;
    }
  });

  it.each(["/onboarding", "/ops"])("is not on %s", (path) => {
    mount(path);
    expect(screen.queryByTestId("worth-bar")).toBeNull();
    expect(api.valuationChanges).not.toHaveBeenCalled();
  });
});

describe("Alert bell", () => {
  it("shows how many messages are unread, on screen and to a screen reader", async () => {
    mount();
    expect(await screen.findByTestId("alert-bell-count")).toHaveTextContent("3");
    const bell = screen.getByTestId("alert-bell");
    expect(bell).toHaveAccessibleName("Alerts, 3 unread");
    expect(bell).toHaveAttribute("href", "/alerts");
  });

  it("is not in the example portfolio, which belongs to nobody", () => {
    mount("/", { ...USER, is_demo: true });
    expect(screen.queryByTestId("alert-bell")).toBeNull();
  });
});

describe("Shell drawer", () => {
  it("does not exist until the menu button is pressed", () => {
    mount();
    expect(screen.queryByTestId("nav-drawer")).toBeNull();

    fireEvent.click(screen.getByTestId("nav-toggle"));

    const drawer = screen.getByTestId("nav-drawer");
    expect(drawer).toHaveAttribute("aria-modal", "true");
    expect(drawer).toHaveAttribute("role", "dialog");
    expect(screen.getByTestId("nav-activity-mobile")).toBeInTheDocument();
  });

  it("locks the page behind it and releases it on close", () => {
    mount();
    fireEvent.click(screen.getByTestId("nav-toggle"));
    expect(document.body.style.overflow).toBe("hidden");

    fireEvent.click(screen.getByTestId("nav-close"));

    expect(screen.queryByTestId("nav-drawer")).toBeNull();
    expect(document.body.style.overflow).not.toBe("hidden");
  });

  it("closes on Escape, like every other overlay", () => {
    mount();
    fireEvent.click(screen.getByTestId("nav-toggle"));
    fireEvent.keyDown(document, { key: "Escape" });
    expect(screen.queryByTestId("nav-drawer")).toBeNull();
  });

  it("closes when a link inside it is followed", () => {
    mount();
    fireEvent.click(screen.getByTestId("nav-toggle"));
    fireEvent.click(screen.getByTestId("nav-activity-mobile"));
    expect(screen.queryByTestId("nav-drawer")).toBeNull();
  });

  it("leaves focus alone when the shell re-renders under it", () => {
    const { rerender } = mount();
    fireEvent.click(screen.getByTestId("nav-toggle"));

    // A keyboard user, three links into the menu.
    const target = screen.getByTestId("nav-research-mobile");
    target.focus();
    expect(document.activeElement).toBe(target);

    // Anything that re-renders `Shell` -- a price poll landing, the active
    // portfolio changing. The close callback used to be a fresh closure each
    // time, and it is a dependency of the drawer's focus effect, so the effect
    // tore down (restoring focus to the opener) and re-ran (sending it to the
    // top of the panel) for a re-render that changed nothing on screen.
    rerender(
      <MemoryRouter>
        <Shell user={USER} onLogout={() => {}} onUserChange={() => {}} />
      </MemoryRouter>
    );

    expect(screen.getByTestId("nav-drawer")).toBeInTheDocument();
    expect(document.activeElement).toBe(target);
  });
});
