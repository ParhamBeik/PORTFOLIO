import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

vi.mock("../api.js", () => ({
  alertMessages: vi.fn(),
  alertOptions: vi.fn(),
  alertUnread: vi.fn(),
  createAlert: vi.fn(() => Promise.resolve({})),
  deleteAlert: vi.fn(() => Promise.resolve(null)),
  listAlerts: vi.fn(),
  readAlertMessages: vi.fn(() => Promise.resolve({ unread: 0 })),
  setAlertActive: vi.fn(() => Promise.resolve({})),
}));

const api = await import("../api.js");
const { default: Alerts, mergeMessages } = await import("./Alerts.jsx");

const COIN = { key: "emami_coin", name: "Emami Coin", name_fa: "", tse_symbol: "", quote_unit: "toman", price: "170000000" };
const SHARE = { key: "kama_stock", name: "Kama", name_fa: "", tse_symbol: "کاما", quote_unit: "rial", price: "1780" };
const ALERT = {
  id: 5, kind: "price_above", asset: SHARE, symbol: "", threshold: "1234.5000", threshold_unit: "rial",
  percent: null, is_active: true, already_past: true,
};
const MESSAGE = {
  id: 9, kind: "price_above", asset: SHARE, threshold: "178.0000", threshold_unit: "toman", price: "1790.0000",
  change_pct: null, filing: null, created_at: "2026-10-05T08:00:00Z", read: false,
};
// Without the invisible marks that keep amounts in order on a Persian page.
const plain = (el) => el.textContent.replace(/[\u2066-\u2069]/g, "").replace(/\u00a0/g, " ");

beforeEach(() => {
  vi.clearAllMocks();
  api.listAlerts.mockResolvedValue({ results: [ALERT] });
  api.alertMessages.mockResolvedValue({ unread: 1, more: false, results: [MESSAGE] });
  api.alertOptions.mockResolvedValue({
    assets: [{ ...COIN, held: false }, { ...SHARE, held: true }, { ...SHARE, key: null, tse_symbol: "فولاد", price: null, held: false }],
    companies: ["کاما", "فولاد"],
  });
});
afterEach(cleanup);

describe("messages", () => {
  it("says what happened with a unit on every price, and marks one read", async () => {
    render(<Alerts />);
    const row = await screen.findByTestId("alerts-message");
    expect(plain(row)).toContain("کاما went above 178 T");
    expect(plain(row)).toContain("Price then: 1,790 ﷼");

    fireEvent.click(screen.getByTestId("alerts-message-read"));
    await waitFor(() => expect(row).toHaveAttribute("data-read", "true"));
    expect(api.readAlertMessages).toHaveBeenCalledWith({ ids: [9] });
    expect(screen.queryByTestId("alerts-read-all")).toBeNull();
  });

  it("marks everything up to the newest message on screen", async () => {
    render(<Alerts />);
    fireEvent.click(await screen.findByTestId("alerts-read-all"));
    await waitFor(() => expect(screen.queryByTestId("alerts-message-read")).toBeNull());
    expect(api.readAlertMessages).toHaveBeenCalledWith({ up_to: 9 });
  });

  it("links a filing only when the server vouches for the address", async () => {
    const filing = { symbol: "کاما", title: "گزارش", link: null };
    api.alertMessages.mockResolvedValue({
      unread: 0, more: false,
      results: [
        { ...MESSAGE, id: 2, kind: "filing", asset: null, filing: { ...filing, link: "https://codal.ir/x" } },
        { ...MESSAGE, id: 1, kind: "filing", asset: null, filing },
      ],
    });
    render(<Alerts />);
    const [linked, bare] = await screen.findAllByTestId("alerts-message");
    expect(within(linked).getByRole("link")).toHaveAttribute("href", "https://codal.ir/x");
    expect(within(bare).queryByRole("link")).toBeNull();
  });

  it("keeps older pages when a new message arrives, and starts over across a gap", () => {
    const row = (id, read = false) => ({ id, read });
    const shown = { items: [row(4), row(3), row(2)], more: true };
    expect(mergeMessages(shown, { results: [row(5), row(4, true)], more: true }))
      .toEqual({ items: [row(5), row(4, true), row(3), row(2)], more: true });
    expect(mergeMessages(shown, { results: [row(9), row(8)], more: true }).items).toEqual([row(9), row(8)]);
  });
});

describe("the list", () => {
  it("shows the exact value, pauses, and deletes only after a yes", async () => {
    render(<Alerts />);
    const row = await screen.findByTestId("alerts-table-row");
    expect(plain(row)).toContain("کاما goes above 1,234.5 ﷼");
    expect(plain(row)).toContain("already past this value");

    fireEvent.click(screen.getByTestId("alerts-toggle-5"));
    await waitFor(() => expect(api.setAlertActive).toHaveBeenCalledWith(5, false));
    await waitFor(() => expect(screen.getByTestId("alerts-delete-5")).toBeEnabled());

    const confirm = vi.spyOn(window, "confirm").mockReturnValueOnce(false).mockReturnValueOnce(true);
    fireEvent.click(screen.getByTestId("alerts-delete-5"));
    expect(api.deleteAlert).not.toHaveBeenCalled();
    fireEvent.click(screen.getByTestId("alerts-delete-5"));
    await waitFor(() => expect(api.deleteAlert).toHaveBeenCalledWith(5));
    confirm.mockRestore();
  });
});

describe("a new alert", () => {
  const open = async () => {
    render(<Alerts />);
    fireEvent.click(screen.getByTestId("alerts-new"));
    await screen.findByTestId("new-alert-asset");
  };
  const set = (id, value) => fireEvent.change(screen.getByTestId(id), { target: { value } });
  const save = () => fireEvent.submit(document.getElementById("new-alert-form"));

  it("starts in the unit the price is shown in: Rial for a share, Toman for a coin", async () => {
    await open();
    // What the person holds is first, so the share is picked already.
    expect(screen.getByTestId("new-alert-unit")).toHaveValue("rial");
    set("new-alert-asset", "1");
    expect(screen.getByTestId("new-alert-unit")).toHaveValue("toman");
    set("new-alert-value", "۱۷۵٬۰۰۰٬۰۰۰");
    save();
    await waitFor(() => expect(api.createAlert).toHaveBeenCalledWith({
      kind: "price_above", asset_key: "emami_coin", threshold: "۱۷۵٬۰۰۰٬۰۰۰", threshold_unit: "toman",
    }));
    await waitFor(() => expect(screen.queryByTestId("new-alert")).toBeNull());
  });

  it("sends the company name for a watched company without a price row", async () => {
    await open();
    set("new-alert-kind", "daily_move");
    set("new-alert-asset", "2");
    set("new-alert-percent", "3");
    save();
    await waitFor(() => expect(api.createAlert).toHaveBeenCalledWith({ kind: "daily_move", symbol: "فولاد", percent: "3" }));
  });

  it("covers every followed company by default, and shows a refusal without closing", async () => {
    api.createAlert.mockRejectedValueOnce(new Error("You already have this alert."));
    await open();
    set("new-alert-kind", "filing");
    save();
    expect(await screen.findByTestId("new-alert-error")).toHaveTextContent("You already have this alert.");
    expect(api.createAlert).toHaveBeenCalledWith({ kind: "filing", symbol: "" });
    expect(screen.getByTestId("new-alert")).toBeInTheDocument();
  });
});
