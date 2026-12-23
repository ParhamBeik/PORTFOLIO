// Integration test: tests React component composition, API response mapping, and UI element rendering
// for the primary Dashboard page against static fixture payloads at the component-boundary tier of the testing pyramid.

import React from "react";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { describe, it, expect, vi, beforeEach } from "vitest";
import { MemoryRouter } from "react-router-dom";
import Dashboard from "./Dashboard.jsx";
import Comparison from "./Comparison.jsx";
import { QuotaWallets } from "./Ops.jsx";

// Mock API endpoints called by Dashboard
vi.mock("../api.js", () => ({
  valuation: vi.fn(),
  valuationChanges: vi.fn(),
  priceHistory: vi.fn(),
  snapshots: vi.fn(),
  getPerformance: vi.fn(),
  accountDataQuality: vi.fn(),
  listLiabilities: vi.fn(),
  listAccounts: vi.fn(),
  frontier: vi.fn(),
  listAssets: vi.fn(),
  robustness: vi.fn(),
  analytics: vi.fn(),
  diversifiers: vi.fn(),
  benchmarks: vi.fn(),
  insights: vi.fn(),
  adminAssetEvidence: vi.fn(),
  updateHolding: vi.fn(),
  removeHolding: vi.fn(),
  comparison: vi.fn(),
  purchaseComparison: vi.fn(() => new Promise(() => {})),
  corporateActionSuggestions: vi.fn(() => Promise.resolve({ results: [] })),
  acceptCorporateAction: vi.fn(),
  dismissCorporateAction: vi.fn(),
}));

// Mock charts component to avoid canvas context dependencies in jsdom
vi.mock("../components/charts.jsx", () => ({
  AreaTrend: () => <div data-testid="chart-area-trend" />,
  Donut: () => <div data-testid="chart-donut" />,
  MiniTrend: () => <svg />,
  GrowthScale: () => null,
  HoldingsMap: ({ groups, onSelect }) => groups.flatMap((g) => g.items).map((d) => (
    <button key={d.key} data-testid="map-tile" onClick={() => onSelect(d)}>{d.name} {d.change}</button>
  )),
  MultiLineTrend: () => <div data-testid="chart-multi-line-trend" />,
  STATUS_COLOR: { good: "#3fb950", warn: "#d29922", critical: "#f85149" },
  useChartTokens: () => ({
    text: "#ffffff",
    muted: "#8b949e",
    surface: "#161b22",
    series: ["#58a6ff", "#3fb950"],
  }),
}));

// Mock PortfolioContext
vi.mock("../components/PortfolioContext.jsx", () => ({
  usePortfolio: () => ({
    activeAccount: { id: 1, name: "Main Portfolio" },
    activeId: 1,
    accounts: [{
      id: 1,
      name: "Main Portfolio",
      holdings: [{ id: 42, asset_key: "kama_stock", quantity: "1000" }],
    }],
    basis: "nominal_toman",
    setBasis: vi.fn(),
    setActive: vi.fn(),
    reload: vi.fn(),
  }),
}));

import * as api from "../api.js";
import { date } from "../format.js";
import { WorthProvider } from "../components/Worth.jsx";

const Home = () => <MemoryRouter><WorthProvider><Dashboard /></WorthProvider></MemoryRouter>;

describe("Page Rendering Tests", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    api.valuationChanges.mockResolvedValue({ assets: {}, holdings: [], totals: {} });
    api.benchmarks.mockResolvedValue({ series: [], unavailable: [] });
  });

  it("does not call a hand-valued house a price that isn't live", async () => {
    // Prod, 2026-10-15: adding a property put "1 of 2 prices aren't live"
    // permanently on the dashboard. A house is valued by hand, never live.
    const item = (key, quality_status, value_toman) => ({
      key, name: key, asset_class: "stock", quantity: "1", unit_price: 1,
      unit_price_currency: "toman", value_toman, value: value_toman, quality_status,
    });
    api.valuation.mockResolvedValue({
      total: 5000908000, total_toman: 5000908000,
      items: [item("house", "manual", 5000000000), item("foolad", "live", 908000)],
      quality_status: "complete",
    });
    api.snapshots.mockResolvedValue({ series: [] });
    api.getPerformance.mockResolvedValue({});
    api.listLiabilities.mockResolvedValue([]);
    api.accountDataQuality.mockResolvedValue({ quality_status: "complete", assets: [] });

    render(<Home />);

    await screen.findByTestId("dashboard-holdings");
    expect(screen.queryByTestId("dashboard-stale-banner")).toBeNull();
  });

  const renderHoldings = async (payload) => {
    api.valuation.mockResolvedValue({ total: 1, quality_status: "complete", ...payload });
    api.snapshots.mockResolvedValue({ series: [] });
    api.getPerformance.mockResolvedValue({});
    api.listLiabilities.mockResolvedValue([]);
    api.accountDataQuality.mockResolvedValue({ quality_status: "complete", assets: [] });
    render(<Home />);
    const rows = await screen.findAllByTestId("dashboard-holdings-table-row");
    return (name) => rows.find((r) => r.textContent.includes(name));
  };

  it("shows amount, unit price and value for every kind of holding", async () => {
    const row = await renderHoldings({
      items: [
        { key: "s", label: "Stock", quantity: "1000", quantity_step: "1", unit_price: 3000, unit_price_currency: "rial", value: 300000, quality_status: "live" },
        { key: "usd_cash", label: "Dollar", quantity: "20", quantity_step: "1", unit_price: 110000, unit_price_currency: "toman", value: 2200000, quality_status: "live" },
        { key: "h", label: "Home", is_house: true, quantity: "100", area_sqm: "91", unit_price: null, price_per_sqm_tomans: 100000000, unit_price_currency: "toman", value: 9100000000, quality_status: "manual" },
        { key: "n", label: "Unpriced", quantity: "5", quantity_step: "1", unit_price: null, unit_price_currency: "toman", value: null, quality_status: "unavailable" },
      ],
      hidden_items: [
        { key: "x", label: "Switched off", is_hidden: true, quantity: "2", quantity_step: "1", unit_price: 0, unit_price_currency: "toman", value: null, quality_status: "unavailable" },
      ],
    });
    expect(screen.getByRole("columnheader", { name: "Unit price" })).toBeInTheDocument();
    for (const text of ["1,000", "3,000 ﷼", "300,000"]) expect(row("Stock")).toHaveTextContent(text);
    for (const text of ["20", "110,000", "2,200,000"]) expect(row("Dollar")).toHaveTextContent(text);
    for (const text of ["91 m²", "100,000,000", "/ m²", "9,100,000,000"]) expect(row("Home")).toHaveTextContent(text);
    for (const name of ["Unpriced", "Switched off"]) {
      expect(row(name).querySelectorAll("td")[2]).toHaveTextContent("—");
      expect(row(name)).not.toHaveTextContent("0 T");
    }
    // Phone cards show it with the other details, not behind "More".
    expect(row("Stock").querySelectorAll("td")[2]).toHaveAttribute("data-meta");
  });

  it("labels unit prices in the basis the server answered in", async () => {
    // The picker (mocked) still says Toman; the payload is what was converted.
    const row = await renderHoldings({
      basis: "usd_denominated",
      items: [
        { key: "s", label: "Stock", quantity: "100000", quantity_step: "1", unit_price: 0.046348, unit_price_currency: "toman", value: 4634.8, quality_status: "live" },
        { key: "h", label: "Home", is_house: true, quantity: "100", area_sqm: "91", unit_price: null, price_per_sqm_tomans: 900, unit_price_currency: "toman", value: 81900, quality_status: "manual" },
      ],
    });
    expect(row("Stock")).toHaveTextContent("$0.046348");
    expect(row("Stock")).toHaveTextContent("$4,634.80");
    expect(row("Home")).toHaveTextContent("$900.00");
    expect(row("Home")).toHaveTextContent("$81,900.00");
  });

  it("renders Dashboard with net worth and asset breakdown", async () => {
    api.valuation.mockResolvedValue({
      total: 500000000,
      total_toman: 500000000,
      delta_24h_toman: 1500000,
      delta_24h_pct: 0.003,
      items: [
        {
          key: "kama_stock",
          name: "Kama Stock",
          symbol: "کاما",
          asset_class: "stock",
          quantity: "1000",
          unit_price: 3000,
          unit_price_currency: "rial",
          value_toman: 300000,
          weight: 0.6,
        },
      ],
      quality_status: "complete",
    });

    api.snapshots.mockResolvedValue({
      series: [
        { date: "2026-09-01", total: 498000000 },
        { date: "2026-09-02", total: 500000000 },
      ],
    });

    api.getPerformance.mockResolvedValue({
      twr: 0.15,
      xirr: 0.18,
      is_estimated: false,
      assets: {
        kama_stock: {
          asset_name: "Kama Stock",
          quantity: "1000",
          quantity_step: "1",
          average_cost_tomans: 250,
          average_cost_currency: "toman",
          total_cost_basis_tomans: 250000,
          current_value_tomans: 300000,
          realized_pnl_tomans: 0,
          unrealized_pnl_tomans: 50000,
        },
      },
    });
    api.listLiabilities.mockResolvedValue([]);
    api.accountDataQuality.mockResolvedValue({
      quality_status: "complete",
      passing_assets: 1,
      assessed_assets: 1,
      assets: [],
    });
    api.analytics.mockResolvedValue({
      sharpe: 1.45,
      volatility: 0.12,
      max_drawdown: -0.08,
      var_95: -0.02,
      cvar_95: -0.03,
      sortino: 1.8,
    });
    api.diversifiers.mockResolvedValue([]);
    api.benchmarks.mockResolvedValue({ series: [], unavailable: [] });
    api.insights.mockResolvedValue({
      concentration: { severity: "ok", message: "No single holding dominates." },
      gold_band: { severity: "ok", message: "Gold allocation is within target band." },
      net_worth_trend: { severity: "info", message: "Not enough history yet." },
    });

    render(
      <Home />
    );

    // Verify page header or title is rendered
    await waitFor(() => {
      expect(screen.getByTestId("dashboard-holdings-table")).toHaveTextContent("Kama Stock");
    });
    expect(await screen.findByTestId("dashboard-holdings")).toBeInTheDocument();
    expect(screen.getByTestId("dashboard-trend")).toBeInTheDocument();
    expect(screen.getByTestId("dashboard-allocation")).toBeInTheDocument();
    expect(screen.getByTestId("dashboard-more")).toBeInTheDocument();
    expect(screen.queryByTestId("dashboard-quality")).toBeNull();
    expect(screen.queryByTestId("dashboard-risk")).toBeNull();
    expect(screen.queryByTestId("dashboard-insights")).toBeNull();
    expect(api.analytics).not.toHaveBeenCalled();
    expect(api.diversifiers).not.toHaveBeenCalled();
    expect(api.insights).not.toHaveBeenCalled();

    // The owner's order: comparison, net worth over time, map, attention
    // beside the money split, holdings, and cost last.
    const order = ["home-market", "dashboard-trend", "home-map", "home-attention", "dashboard-allocation", "dashboard-holdings", "dashboard-performance"]
      .map((id) => screen.getByTestId(id));
    order.slice(1).forEach((el, i) =>
      expect(order[i].compareDocumentPosition(el) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy());
    expect(await screen.findByTestId("dashboard-performance-table")).toHaveTextContent("250,000 T");
  });

  const CHANGES = {
    totals: { day: { effect: -30, change: -0.001, missing: [] } },
    assets: {
      coin: { trend: [1, 2], changes: { day: { change: 0.02, reason: null }, 365: { change: 0.5, reason: null } } },
      share: { trend: [2, 1], changes: { day: { change: -0.05, reason: null }, 365: { change: null, reason: "no_history" } } },
    },
    holdings: [
      { account_id: 1, key: "coin", effects: { day: 20, 365: 300 } },
      { account_id: 1, key: "share", effects: { day: -50, 365: null } },
    ],
  };
  const HELD = [
    { key: "coin", label: "Coin", class: "Gold", quantity: "1", quantity_step: "1", unit_price: 1000, unit_price_currency: "toman", value: 1000, quality_status: "live" },
    { key: "share", label: "Share", class: "Stock", quantity: "10", quantity_step: "1", unit_price: 950, unit_price_currency: "rial", value: 950, quality_status: "live" },
    { key: "flat", label: "Flat", class: "Real Estate", is_house: true, quantity: "1", area_sqm: "50", price_per_sqm_tomans: 10, value: 500, quality_status: "stale", age_seconds: 120 * 86400 },
  ];

  it("shows the same change in the effects list, the table and the map, and none it does not have", async () => {
    api.valuationChanges.mockResolvedValue(CHANGES);
    const row = await renderHoldings({
      items: HELD,
      liabilities: [{ id: 9, label: "Mortgage", amount_tomans: 200 }],
      total_liabilities: 200,
    });
    await waitFor(() => expect(row("Coin")).toHaveTextContent("+2%"));
    expect(row("Coin")).toHaveTextContent("+50%");
    // No price a year ago: empty, never zero.
    expect(row("Share")).toHaveTextContent("-5%");
    expect(row("Share").querySelector('[title="There is no price from that far back."]')).toHaveTextContent("—");
    expect(row("Flat")).not.toHaveTextContent("%0");
    expect(screen.getByTestId("home-effects-sum")).toHaveTextContent("-30");
    expect(screen.getByTestId("home-effects-missing")).toHaveTextContent("Flat");
    // The house is off the map until asked for, and loans close the table.
    expect(screen.getAllByTestId("map-tile")).toHaveLength(2);
    fireEvent.click(screen.getByTestId("home-map-house"));
    expect(screen.getAllByTestId("map-tile")).toHaveLength(3);
    expect(screen.getAllByTestId("dashboard-holdings-table-row").at(-1)).toHaveTextContent("Mortgage");
    expect(screen.getByTestId("dashboard-allocation-table")).toHaveTextContent("-200 T");
  });

  it("puts a share's filings beside its move, and asks once unless an alert already told", async () => {
    const filing = (id, date) => ({ id, title: `Filing ${id}`, link: `https://codal.ir/${id}`, date, time: "08:10", new: id === 2 });
    const told = (alerted) => ({
      ...CHANGES,
      totals: { day: { ...CHANGES.totals.day, causes: [
        { class: "Stock", effect: -50, change: -0.05, keys: ["share"] }, { class: "Gold", effect: 20, change: 0.02, keys: ["coin"] },
      ] } },
      assets: { ...CHANGES.assets, share: { ...CHANGES.assets.share, session: "2026-12-16" } },
      companies: { share: { filings: [filing(2, "2026-12-16"), filing(1, "2026-12-12")], adjusted_on: [], alerted } },
    });
    api.valuationChanges.mockResolvedValue(told(false));
    await renderHoldings({ items: HELD });
    expect(await screen.findByTestId("home-effects-verdict")).toHaveTextContent(/Down 30 Toman, because .*Share.* fell .*5%.*On the other side, .*Coin.* rose .*2%/);
    const [first, second] = screen.getAllByTestId("home-effects-filing");
    expect(first).toHaveTextContent("Filed on the same day");
    expect(second).not.toHaveTextContent("same day");
    expect(screen.getByRole("link", { name: "Filing 2" })).toHaveAttribute("href", "https://codal.ir/2");
    expect(screen.getByTestId("home-attention-filing")).toHaveTextContent("Filing 2");
    cleanup();
    api.valuationChanges.mockResolvedValue(told(true));
    await renderHoldings({ items: HELD });
    await screen.findAllByTestId("home-effects-filing");
    expect(screen.queryByTestId("home-attention-filing")).toBeNull();
  });

  it("lists what needs attention, and only what the server can prove", async () => {
    await renderHoldings({ items: HELD, excluded: [{ account_id: 1, asset_key: "share", reason: "missing_price" }] });
    expect(await screen.findByTestId("home-attention-house")).toHaveTextContent("120d ago");
    expect(screen.getByTestId("home-attention-price")).toHaveTextContent("Share");
    expect(screen.queryByTestId("home-attention-shares")).toBeNull();
  });

  it("opens a holding from the map and gives focus back on Escape", async () => {
    api.valuationChanges.mockResolvedValue(CHANGES);
    api.priceHistory.mockResolvedValue({ asset: { unit: "Toman" }, points: [] });
    await renderHoldings({ items: HELD });
    const tile = (await screen.findAllByTestId("map-tile"))[0];
    tile.focus();
    fireEvent.click(tile);
    expect(screen.getByTestId("home-holding")).toHaveTextContent("Coin");
    fireEvent.keyDown(document, { key: "Escape" });
    expect(screen.queryByTestId("home-holding")).toBeNull();
    expect(tile).toHaveFocus();
  });

  it("calls a comparison with nothing to compare empty, not failed", async () => {
    api.benchmarks.mockRejectedValue(Object.assign(new Error("No priced holdings to compare yet."), { status: 400 }));
    await renderHoldings({ items: HELD.slice(2) });
    expect(await screen.findByTestId("home-market-empty")).toBeInTheDocument();
  });

  it("compares over All, says since when, and names a line it leaves out", async () => {
    const day = (ago) => `${new Date(Date.now() - ago * 86400000).toISOString().slice(0, 10)}T00:00:00+00:00`;
    api.benchmarks.mockImplementation(async (_account, { window }) => ({
      requested_window: window, requested_window_days: window === "all" ? 144 : window,
      labels: { portfolio: "Your portfolio", gold_18k_gram: "18k gold" },
      series: [
        { x: day(150), portfolio: 90, gold_18k_gram: 100 },
        { x: day(144), portfolio: 100, gold_18k_gram: 100 },
        { x: day(0), portfolio: 120, gold_18k_gram: 110 },
      ],
      unavailable: window === "all" ? [{ key: "euro_cash", label: "Euro", reason: "its history starts after this window does" }] : [],
    }));
    await renderHoldings({ items: HELD });
    fireEvent.click(await screen.findByTestId("home-market-period-all"));
    await waitFor(() => expect(api.benchmarks).toHaveBeenLastCalledWith(1, { window: "all" }));
    expect(await screen.findByTestId("home-market-all")).toBeInTheDocument();
    // From the day tracking began, not from the server's spare days before it.
    expect(screen.getByTestId("home-market-table")).toHaveTextContent("+20%");
    expect(screen.getByTestId("home-market")).toHaveTextContent(`Since ${date(day(144))}: 10 points ahead of gold.`);
    expect(screen.getByTestId("home-market")).toHaveTextContent("Euro not shown: its history starts after this window does.");
    expect(screen.queryByTestId("home-market-short")).toBeNull();
    expect(screen.queryByTestId("home-map-period-all")).toBeNull();
  });

  it("builds the table one target at a time and follows adds and removals", async () => {
    const series = [
      { label: "Mine", unit: "toman", points: [{ date: "2026-09-01", value: 10 }] },
      { label: "x", unit: "toman", points: [{ date: "2026-09-01", value: 20 }] },
    ];
    const subject = {
      key: "mine", label: "Mine", units: 27000000,
      invested_tomans: 4761305759, value_tomans: 17469000000,
      price: { value: 6470, unit: "IRR" }, priced_live: true, end_date: "2026-10-12",
    };
    const ROWS = {
      gold: {
        key: "gold", label: "Gold", units: 1218.4,
        value_tomans: 31631961015, actual_tomans: 17469000000,
        invested_tomans: 4761305759, difference_tomans: -14162961015,
        difference_pct: -44.77, breakeven_price: { value: 11716, unit: "IRR" },
        start_date: "2022-01-05", end_date: "2026-10-12", window_days: 1743,
        series, warnings: [],
      },
      coin: { key: "coin", label: "Coin", reason: "missing_price_history", detail: "No usable price history for Coin." },
      euro: {
        key: "euro", label: "Euro", units: 0.25,
        value_tomans: 900000000, actual_tomans: 800000000,
        invested_tomans: 700000000, difference_tomans: -100000000,
        difference_pct: -11.1, breakeven_price: { value: 333, unit: "IRR" },
        start_date: "2022-01-05", end_date: "2026-09-20", window_days: 1720,
        series, warnings: [],
      },
    };
    api.comparison.mockImplementation((_accountId, options) => {
      if (!options) {
        return Promise.resolve({
          holdings: [
            { key: "unpriced", label: "Unpriced", priced: false },
            { key: "mine", label: "Mine", priced: true },
          ],
          targets: [
            { key: "gold", label: "Gold" },
            { key: "coin", label: "Coin" },
            { key: "euro", label: "Euro" },
          ],
          default_targets: ["gold", "coin", "euro"],
          omitted_holdings: [],
        });
      }
      return Promise.resolve({ subject, rows: [ROWS[options.targets[0]]], requested_days: null });
    });

    render(
      <MemoryRouter>
        <Comparison />
      </MemoryRouter>
    );

    const table = await screen.findByTestId("comparison-table");
    await waitFor(() => expect(table).toHaveTextContent("0.25"));
    // Opens on the holding that has money in it, one request per target.
    const asked = api.comparison.mock.calls.filter(([, o]) => o).map(([, o]) => o);
    expect(asked.every((o) => o.subject === "mine" && o.targets.length === 1)).toBe(true);
    expect(asked.map((o) => o.targets[0])).toEqual(["gold", "coin", "euro"]);

    expect(table).toHaveTextContent("14,162,961,015 T");
    expect(table).not.toHaveTextContent("-14,162,961,015 T");
    expect(table).toHaveTextContent("-44.8%");
    expect(table).toHaveTextContent("11,716 ﷼");
    expect(table).toHaveTextContent("No usable price history for Coin.");
    expect(screen.getByTestId("comparison-price")).toHaveTextContent("6,470 ﷼");
    // The euro's series stopped early: its value is dated, not called today's.
    expect(screen.getAllByTestId("comparison-row-as-of")).toHaveLength(1);

    // Removing is immediate and fetches nothing; putting it back is cached.
    const before = api.comparison.mock.calls.length;
    fireEvent.click(screen.getByRole("button", { name: /Remove Gold/ }));
    expect(screen.getByTestId("comparison-table")).not.toHaveTextContent("31,631,961,015 T");
    expect(screen.getByTestId("comparison-table")).toHaveTextContent("Euro");
    expect(api.comparison.mock.calls.length).toBe(before);
  });

  it("answers from recorded purchases, and says so when it has only today's holdings", async () => {
    api.comparison.mockImplementation(() => new Promise(() => {}));
    const bought = {
      since: "2026-01-05", put_in: 1000, counted_value: 1500, held_value: 3000, index_date: null,
      series: [
        { x: "2026-01-05", portfolio: 1000, gold_18k_gram: 1000, usd_cash: 1000, put_in: 1000 },
        { x: "2026-12-23", portfolio: 1500, gold_18k_gram: 1800, usd_cash: 1200, put_in: 1000 },
      ],
      lines: [
        { key: "portfolio", value: 1500, growth: 0.5 },
        { key: "gold_18k_gram", value: 1800, growth: 0.8 },
        { key: "usd_cash", value: 1200, growth: 0.2 },
      ],
      unavailable: [],
      left_out: [{ key: "kama_stock", label: "Kama", reason: "no_purchase" }],
    };
    api.purchaseComparison.mockResolvedValueOnce(bought);
    const page = <MemoryRouter><Comparison /></MemoryRouter>;
    const { unmount } = render(page);
    expect(await screen.findByTestId("beat-answer")).toHaveTextContent("Your purchases beat the dollar, but not gold.");
    expect(screen.getByTestId("beat-share")).toHaveTextContent("50%");
    expect(screen.queryByTestId("beat-starts-low")).toBeNull();
    expect(screen.getByTestId("beat-left-out")).toHaveTextContent("Kama");
    unmount();

    // Nothing bought on record: the other question, never worded as purchases.
    api.purchaseComparison.mockResolvedValueOnce({ ...bought, since: null, put_in: 0, series: [], lines: [] });
    api.benchmarks.mockResolvedValue({
      window: 365, unavailable: [],
      labels: { portfolio: "You", gold_18k_gram: "18k gold", usd_cash: "US dollar" },
      series: [
        { x: "2025-01-01T00:00:00Z", portfolio: 100, gold_18k_gram: 100, usd_cash: 100 },
        { x: new Date().toISOString(), portfolio: 150, gold_18k_gram: 120, usd_cash: 110 },
      ],
    });
    render(page);
    const answer = await screen.findByTestId("beat-answer");
    expect(answer).toHaveTextContent("What you hold now beat both gold and the dollar.");
    expect(answer).toHaveTextContent("It is not what your purchases really did.");
  });

  it("keeps the table when one target is rate-limited, and retries just that row", async () => {
    let busy = true;
    api.comparison.mockImplementation((_accountId, options) => {
      if (!options) {
        return Promise.resolve({
          holdings: [{ key: "mine", label: "Mine", priced: true }],
          targets: [{ key: "gold", label: "Gold" }, { key: "coin", label: "Coin" }],
          default_targets: ["gold", "coin"],
          omitted_holdings: [],
        });
      }
      const key = options.targets[0];
      if (key === "coin" && busy) {
        busy = false;
        return Promise.reject(Object.assign(new Error("Too many requests."), { status: 429 }));
      }
      return Promise.resolve({
        subject: { key: "mine", label: "Mine", units: 10, invested_tomans: 100, value_tomans: 200, price: { value: 200, unit: "IRT" }, end_date: "2026-10-12" },
        rows: [{ key, label: key === "gold" ? "Gold" : "Coin", units: 1, value_tomans: 300, actual_tomans: 200, invested_tomans: 100, difference_tomans: -100, difference_pct: -33.3, breakeven_price: { value: 300, unit: "IRT" }, start_date: "2026-01-01", end_date: "2026-10-12", window_days: 280, series: [], warnings: [] }],
      });
    });

    render(
      <MemoryRouter>
        <Comparison />
      </MemoryRouter>
    );

    const table = await screen.findByTestId("comparison-table");
    await waitFor(() => expect(table).toHaveTextContent("Too many requests."));
    expect(table).toHaveTextContent("Gold");
    fireEvent.click(screen.getByTestId("comparison-row-retry"));
    await waitFor(() => expect(screen.getByTestId("comparison-table")).not.toHaveTextContent("Too many requests."));
  });

  it("renders an unmetered provider product without a false zero ceiling", () => {
    render(
      <QuotaWallets
        quota={{
          plans: {
            market_cgcc: {
              plan: "market_cgcc",
              metered: false,
              used: 475,
              archive_used: 200,
              live_used: 250,
              other_used: 25,
              unattributed: 0,
            },
          },
        }}
      />
    );

    expect(screen.getByText("Unmetered")).toBeInTheDocument();
    expect(screen.getByText("provider-billed requests")).toBeInTheDocument();
    expect(screen.getByText(/Provider counter not observed/)).toBeInTheDocument();
    expect(screen.queryByText(/\/ 0 provider-billed requests/)).not.toBeInTheDocument();
  });
});
