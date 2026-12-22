/**
 * The sale step: what it shows before Save, and the price it records.
 *
 * Mounted for real because the numbers come from three places (the holding, the
 * live price map and the performance table) and only meet on this screen.
 */
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

const COIN = { key: "quarter_coin", name: "Quarter Coin", asset_class: "Gold", quantity_step: "1" };

vi.mock("../api.js", () => ({
  addProperty: vi.fn(),
  createLedgerEntry: vi.fn(),
  ensureAsset: vi.fn(),
  getPerformance: vi.fn(),
  latestPrices: vi.fn(),
  listAssets: vi.fn(),
  searchAssetCatalog: vi.fn(),
  trade: vi.fn(),
  updateHolding: vi.fn(),
}));

const api = await import("../api.js");
const { default: AddTransactionDialog } = await import("./AddTransactionDialog.jsx");

const text = (id) => screen.getByTestId(id).textContent;

async function openSale(quantity) {
  render(
    <AddTransactionDialog
      accountId={13}
      accounts={[{ id: 13, name: "Mother", track_cash: false }]}
      holdings={[{ asset_key: COIN.key, account_id: 13, quantity: "10" }]}
      onClose={() => {}}
    />
  );
  fireEvent.click(screen.getByTestId("add-transaction-category-gold"));
  fireEvent.click(await screen.findByTestId("add-transaction-asset-quarter_coin"));
  fireEvent.click(screen.getByTestId("add-transaction-action-sell"));
  fireEvent.change(screen.getByTestId("add-transaction-quantity"), { target: { value: quantity } });
}

describe("selling", () => {
  beforeEach(() => {
    api.listAssets.mockResolvedValue([COIN]);
    api.searchAssetCatalog.mockResolvedValue([COIN]);
    api.latestPrices.mockResolvedValue({ quarter_coin: 60000000 });
    api.getPerformance.mockResolvedValue({ assets: { quarter_coin: { cost_basis_known: false } } });
    api.trade.mockResolvedValue({});
  });
  afterEach(() => {
    cleanup();
    vi.clearAllMocks();
  });

  it("shows what is held, what is left, the price now and the money", async () => {
    await openSale("4");
    fireEvent.click(screen.getByTestId("add-transaction-next"));

    await waitFor(() => expect(screen.getByTestId("add-transaction-price").value).toBe("60000000"));
    expect(text("add-transaction-sale-held")).toBe("10");
    expect(text("add-transaction-sale-left")).toBe("6");
    expect(text("add-transaction-sale-money")).toContain("240,000,000");
    expect(await screen.findByTestId("add-transaction-sale-no-cost")).toBeTruthy();
    expect(screen.getByTestId("add-transaction-sale-no-cash")).toBeTruthy();

    fireEvent.change(screen.getByTestId("add-transaction-price"), { target: { value: "50000000" } });
    expect(text("add-transaction-sale-money")).toContain("200,000,000");
    fireEvent.click(screen.getByTestId("add-transaction-save"));
    await waitFor(() => expect(api.trade).toHaveBeenCalled());
    expect(api.trade.mock.calls[0][1]).toMatchObject({
      side: "sell", quantity: "4", priceTomans: "50000000",
    });
  });

  it("says nothing about cost when the cost is known, and refuses an oversell", async () => {
    api.getPerformance.mockResolvedValue({ assets: { quarter_coin: { cost_basis_known: true } } });
    await openSale("11");
    expect(screen.getByTestId("add-transaction-oversell")).toBeTruthy();
    expect(screen.getByTestId("add-transaction-next").disabled).toBe(true);
    fireEvent.change(screen.getByTestId("add-transaction-quantity"), { target: { value: "10" } });
    fireEvent.click(screen.getByTestId("add-transaction-next"));
    expect(text("add-transaction-sale-left")).toBe("0");
    await waitFor(() => expect(api.getPerformance).toHaveBeenCalled());
    expect(screen.queryByTestId("add-transaction-sale-no-cost")).toBeNull();
  });
});
