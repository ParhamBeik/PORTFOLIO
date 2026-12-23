import { expect, test } from "@playwright/test";

/**
 * Layout guard: the bugs a phone finds and a desktop review does not.
 *
 * Every check here is one that shipped broken and was found by hand:
 *   - a page wider than the phone (a tab row in a card header stretched the
 *     whole page sideways to 631px on a 390px screen);
 *   - a chart tooltip placed off the screen edge (tapping the allocation ring
 *     put it 22px past the left edge, the asset name cut off);
 *   - English left in the Persian UI, which the bidi algorithm then reorders
 *     ("9 of 10 prices aren't live" printed as "of 10 prices ... 9").
 *
 * The API is a fixture, so this runs without a backend or credentials and
 * fails only for the layout, never for the data.
 */

const DAY = 86400000;
const today = Date.UTC(2026, 9, 5);
const iso = (t) => new Date(t).toISOString().slice(0, 10);

const accounts = [
  { id: 7, name: "اصلی", goal: "", holdings: [{ id: 1, asset_key: "emami_coin", quantity: "3", label: "سکه امامی" }] },
  // A long name: it used to widen the header picker and double every phone card.
  { id: 8, name: "پس‌انداز بلندمدت بچه‌ها برای دانشگاه و خرید خانه در آینده", goal: "", holdings: [{ id: 2, asset_key: "kama_stock", quantity: "250000", label: "کاما" }] },
];

const items = [
  { key: "emami_coin", label: "سکه امامی", class: "Gold", quantity: "3", quantity_step: "1", unit_price: "176000000", unit_price_currency: "toman", value: "528000000", quality_status: "live", account_id: 7, account_name: accounts[0].name, priced_at: new Date(today).toISOString(), age_seconds: 120 },
  { key: "kama_stock", label: "کاما", class: "Stock", quantity: "250000", quantity_step: "1", unit_price: "1780", unit_price_currency: "rial", value: "44500000", quality_status: "stale", account_id: 8, account_name: accounts[1].name, priced_at: new Date(today).toISOString(), age_seconds: 9000 },
];

const valuation = {
  total: "1572500000", cash_tomans: "1000000000", basis: "nominal_toman",
  totals: { toman: "1572500000", usd: "13270.04", eur: null },
  total_assets: 2, priced_assets: 2, quality_status: "partial", excluded: [], liabilities: [], total_liabilities: 0,
  items, hidden_items: [],
  markets: [
    { market: "stocks", label: "Stocks", open: false, last_priced_at: new Date(today).toISOString() },
    { market: "gold_fx", label: "Gold & FX", open: true, last_priced_at: new Date(today).toISOString() },
  ],
  accounts: accounts.map((a, i) => ({
    id: a.id, name: a.name, total: i ? "44500000" : "1528000000", cash_tomans: i ? "0" : "1000000000",
    items: items.filter((it) => it.account_id === a.id), hidden_items: [], liabilities: [], total_liabilities: 0,
  })),
};

// Thirty days that move, so the chart has a line to hover and ticks to label.
const series = Array.from({ length: 30 }, (_, i) => ({
  date: iso(today - (29 - i) * DAY),
  total: String(1500000000 + Math.round(Math.sin(i / 4) * 40000000) + i * 2000000),
  is_estimated: i < 20,
}));

const move = (change) => ({ change, since: iso(today - DAY), reason: change == null ? "no_history" : null });
const cause = (group, effect, change, key) => ({ class: group, effect, change, keys: [key] });
// Every sentence the effects card can print at once: a closed market, gold beside
// a coin, a lowered share price, and filings with the longest real titles.
const changes = {
  trend_dates: [iso(today), iso(today + DAY)],
  companies: {
    kama_stock: {
      alerted: false, adjusted_on: [iso(today)],
      filings: [
        { id: 2, title: "اطلاعات و صورت‌های مالی میاندوره‌ای تلفیقی دورهٔ ۶ ماهه منتهی به ۱۴۰۵/۰۶/۳۱ (حسابرسی نشده) (اصلاحیه)", link: "https://www.codal.ir/Reports/Decision.aspx?LetterSerial=x", date: iso(today), time: "18:21", new: true },
        { id: 1, title: "گزارش فعالیت ماهانه دوره ۱ ماهه منتهی به ۱۴۰۵/۰۶/۳۱", link: "https://www.codal.ir/Reports/Decision.aspx?LetterSerial=y", date: iso(today - 3 * DAY), time: "09:05", new: false },
      ],
    },
  },
  basis: "nominal_toman", total: 1572500000, periods: ["day", "30", "90", "365"],
  assets: {
    emami_coin: { session: iso(today), trend: Array.from({ length: 28 }, (_, i) => 100 + i), changes: { day: move(-0.006), 30: move(0.021), 90: move(0.16), 365: move(0.567) } },
    kama_stock: { session: iso(today), trend: Array.from({ length: 28 }, (_, i) => 100 - i), changes: { day: move(0.028), 30: move(-0.12), 90: move(-0.03), 365: move(null) } },
  },
  holdings: [
    { account_id: 7, key: "emami_coin", value: 528000000, effects: { day: -3187123, 30: 10859941, 90: 72827586, 365: 191055520 }, beside: { day: { key: "gold_18k_gram", change: -0.004, effect: -2124748 } } },
    { account_id: 8, key: "kama_stock", value: 44500000, effects: { day: 1212062, 30: -6068182, 90: -1376289, 365: null } },
  ],
  totals: {
    day: { effect: -1975061, change: -0.00125, missing: [], causes: [cause("Gold", -3187123, -0.006, "emami_coin"), cause("Stock", 1212062, 0.028, "kama_stock")] }, 30: { effect: 4791759, change: 0.003, missing: [] },
    90: { effect: 71451297, change: 0.047, missing: [] }, 365: { effect: 191055520, change: 0.138, missing: ["kama_stock"] },
  },
};

const line = (i, by) => 100 + i * by + Math.sin(i / 3) * 2;
const benchmarks = {
  basis: "nominal_toman", window: 365, requested_window: 365,
  data_window: { start: series[0].date, end: series[29].date, observations: 30 },
  series: series.map((s, i) => ({ x: `${s.date}T00:00:00+00:00`, portfolio: line(i, 0.5), gold_18k_gram: line(i, 0.6), usd_cash: line(i, 0.3), euro_cash: line(i, 0.31), tse_index: line(i, 0.29) })),
  labels: { portfolio: "Your portfolio", gold_18k_gram: "18k gold", usd_cash: "US dollar", euro_cash: "Euro", tse_index: "TSE index (TEDPIX)" },
  unavailable: [{ key: "emami_coin", label: "Emami coin", reason: "its price history has gaps" }],
};

// The longest sentences the Alerts page can print, in both units.
const coin = { key: "emami_coin", name: "Emami Coin", name_fa: "سکه امامی", tse_symbol: "", asset_class: "Gold", quote_unit: "toman", price: "176000000" };
const share = { key: "kama_stock", name: "Kama", name_fa: "کاما", tse_symbol: "کاما", asset_class: "Stock", quote_unit: "rial", price: "1780" };
const alert = (id, fields) => ({
  id, asset: null, symbol: "", threshold: null, threshold_unit: "", percent: null,
  is_active: true, already_past: false, last_fired_at: null, created_at: new Date(today).toISOString(), ...fields,
});
const message = (id, fields) => ({
  id, asset: null, threshold: null, threshold_unit: "", price: null, change_pct: null, filing: null,
  created_at: new Date(today).toISOString(), read: false, ...fields,
});
const alerts = [
  alert(1, { kind: "price_above", asset: coin, threshold: "170000000.0000", threshold_unit: "toman", already_past: true }),
  alert(2, { kind: "price_below", asset: share, threshold: "1650.5000", threshold_unit: "rial" }),
  alert(3, { kind: "daily_move", asset: coin, percent: "3.50", is_active: false }),
  alert(4, { kind: "filing" }),
];
const messages = [
  message(12, { kind: "filing", filing: { symbol: "کاما", title: "اطلاعات و صورت‌های مالی میاندوره‌ای دورهٔ ۶ ماهه منتهی به ۱۴۰۵/۰۶/۳۱ (حسابرسی نشده)", link: "https://www.codal.ir/Reports/Decision.aspx?LetterSerial=x" } }),
  message(11, { kind: "price_above", asset: coin, threshold: "170000000.0000", threshold_unit: "toman", price: "170450000.0000" }),
  message(10, { kind: "daily_move", asset: share, price: "1780.0000", change_pct: "-4.20", read: true }),
];

// Compare: 400 days of purchases in three steps, with amounts in the billions.
const putIn = (i) => (i < 120 ? 900000000 : i < 260 ? 1300000000 : 1650000000);
const purchases = {
  since: iso(today - 399 * DAY), put_in: 1650000000, counted_value: 2310000000, held_value: 3080000000,
  basis: "nominal_toman", starts_low: true, index_date: iso(today - 3 * DAY),
  series: Array.from({ length: 400 }, (_, i) => {
    const grown = (by) => Math.round(putIn(i) * (1 + (by * i) / 399 + Math.sin(i / 9) * 0.015));
    return { x: iso(today - (399 - i) * DAY), portfolio: grown(0.4), gold_18k_gram: grown(0.52), emami_coin: grown(0.47), usd_cash: grown(0.24), euro_cash: grown(0.26), tse_index: grown(0.12), put_in: putIn(i) };
  }),
  lines: [["portfolio", 0.4], ["gold_18k_gram", 0.52], ["emami_coin", 0.47], ["usd_cash", 0.24], ["tse_index", 0.12]]
    .map(([key, growth]) => ({ key, growth, value: Math.round(1650000000 * (1 + growth)) })),
  unavailable: [{ key: "euro_cash", label: "Euro", reason: "it has no price on a day you bought something" }],
  left_out: [
    { key: "kama_stock", label: "کاما", reason: "no_purchase" },
    { key: "home", label: "آپارتمان", reason: "property" },
    { key: "emami_coin", label: "سکه امامی", reason: "part_without_cost" },
  ],
};

function respond(path, query) {
  if (path === "/api/comparison/" && query.get("view") === "purchases") return purchases;
  if (path === "/api/alerts/") return { results: alerts };
  if (path === "/api/alerts/options/") return { assets: [{ ...coin, held: true }, { ...share, held: true }], companies: ["کاما"] };
  if (path === "/api/alerts/unread/") return { unread: 120 };
  if (path === "/api/alerts/messages/") return { unread: 2, more: true, results: messages };
  if (path === "/api/token/refresh/") return { access: "fixture-access" };
  if (path === "/api/auth/me/") return { id: 1, email: "fixture@example.test", role: "user", risk_profile: "balanced", date_joined: "2026-01-01T00:00:00Z" };
  if (path === "/api/auth/csrf/") return {};
  if (path === "/api/accounts/") return accounts;
  if (path === "/api/valuation/") return valuation;
  if (path === "/api/valuation/changes/") return changes;
  if (path === "/api/analytics/benchmarks/") return benchmarks;
  if (path === "/api/snapshots/") return { basis: "nominal_toman", series, trades: [] };
  if (/^\/api\/accounts\/\d+\/liabilities\/$/.test(path)) return [];
  if (/^\/api\/accounts\/\d+\/performance\/$/.test(path)) {
    return { performance_available: false, reason: "opening_baseline_missing", detail: "Complete an opening baseline before calculating performance." };
  }
  if (path === "/api/corporate-actions/") return { results: [] };
  if (path === "/api/ledger/") return [];
  if (path === "/api/assets/") {
    return [{ id: 1, key: "emami_coin", name: "Emami Coin", name_fa: "سکه امامی", asset_class: "Gold", is_manual: false, is_house: false, is_active: true, tse_symbol: "", quantity_step: "1" }];
  }
  if (path === "/api/assets/catalog/") {
    return [{ key: "emami_coin", name: "Emami Coin", name_fa: "سکه امامی", asset_class: "Gold", is_manual: false, source: "gold", symbol: "IR_COIN_EMAMI" }];
  }
  if (path === "/api/guidance/") return { risk_profile: "balanced", personal: null, benchmark: null, basis: "real_toman" };
  return null;
}

async function fixtureApi(page, { lang } = {}) {
  await page.addInitScript((l) => {
    localStorage.setItem("lattice_session", "1");
    if (l) localStorage.setItem("lang", l);
  }, lang || "");
  await page.route("**/api/**", (route) => {
    const url = new URL(route.request().url());
    const body = respond(url.pathname, url.searchParams);
    if (body === null) {
      return route.fulfill({ status: 503, contentType: "application/json", body: '{"detail":"Fixture unavailable"}' });
    }
    return route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify(body) });
  });
}

/** Elements that reach past the viewport, outside any element that scrolls on purpose. */
function overflow(page, width) {
  return page.evaluate((vw) => {
    const clipped = (el) => {
      for (let a = el.parentElement; a && a !== document.body; a = a.parentElement) {
        if (getComputedStyle(a).overflowX !== "visible") return true;
      }
      return false;
    };
    const out = [];
    for (const el of document.querySelectorAll("body *")) {
      const r = el.getBoundingClientRect();
      if (r.width && (r.right > vw + 1 || r.left < -1) && !clipped(el) && getComputedStyle(el).position !== "fixed") {
        out.push(`${el.tagName.toLowerCase()}[data-testid=${el.getAttribute("data-testid")}] ${Math.round(r.left)}..${Math.round(r.right)}`);
      }
    }
    return { scrollWidth: document.documentElement.scrollWidth, offenders: out.slice(0, 5) };
  }, width);
}

async function settle(page) {
  await page.waitForLoadState("networkidle").catch(() => {});
  // Charts initialise as they near the viewport; walk the page once.
  await page.evaluate(async () => {
    for (let y = 0; y < document.body.scrollHeight; y += 500) {
      window.scrollTo(0, y);
      await new Promise((r) => setTimeout(r, 60));
    }
    window.scrollTo(0, 0);
  });
  await page.waitForTimeout(300);
}

const WIDTHS = [360, 390, 768, 1280, 1920];
const ROUTES = ["/", "/?view=breakdown", "/activity", "/compare", "/alerts"];

for (const width of WIDTHS) {
  for (const scheme of ["light", "dark"]) {
    test(`no page is wider than the screen at ${width}px (${scheme})`, async ({ page }) => {
      await page.emulateMedia({ colorScheme: scheme });
      await page.setViewportSize({ width, height: 860 });
      await fixtureApi(page);
      for (const route of ROUTES) {
        await page.goto(route);
        await settle(page);
        const { scrollWidth, offenders } = await overflow(page, width);
        expect(scrollWidth, `${route} scrolls sideways at ${width}px: ${offenders.join("; ")}`).toBeLessThanOrEqual(width);
      }
    });
  }
}

for (const width of [390, 1280]) {
  test(`chart tooltips stay on screen at ${width}px`, async ({ page }) => {
    await page.setViewportSize({ width, height: 860 });
    await fixtureApi(page);
    await page.goto("/");
    await settle(page);
    const charts = page.locator("[data-testid=dashboard-trend] canvas, [data-testid=home-market] canvas");
    expect(await charts.count()).toBe(2);
    for (const canvas of await charts.all()) {
      await canvas.scrollIntoViewIfNeeded();
      const box = await canvas.boundingBox();
      // The edges are where an unconfined tooltip escapes.
      for (const fx of [0.04, 0.5, 0.96]) {
        for (const fy of [0.15, 0.5]) {
          await page.mouse.move(box.x + box.width * fx, box.y + box.height * fy);
          await page.waitForTimeout(120);
          const tip = await page.evaluate(() => {
            const el = [...document.querySelectorAll("div")].find(
              (d) => d.style.zIndex === "9999999" && d.style.display !== "none" && d.offsetWidth
            );
            if (!el) return null;
            const r = el.getBoundingClientRect();
            return { left: r.left, right: r.right };
          });
          if (tip) {
            expect(tip.left, "tooltip past the left edge").toBeGreaterThanOrEqual(0);
            expect(tip.right, "tooltip past the right edge").toBeLessThanOrEqual(width);
          }
        }
      }
    }
  });
}

// The header's blur boxes in anything fixed inside it: these dialogs opened cut
// down to the header's own height, with their buttons out of reach.
for (const width of [393, 1280]) {
  test(`dialogs from the account menu open whole at ${width}px`, async ({ page }) => {
    await page.setViewportSize({ width, height: 860 });
    await fixtureApi(page);
    await page.goto("/");
    if (width < 768) await page.getByTestId("nav-toggle").click();
    await page.getByTestId(width < 768 ? "user-email-mobile" : "user-email").click();
    for (const name of ["password", "delete"]) {
      await page.getByTestId(name === "password" ? "account-change-password" : "account-delete").click();
      await expect(page.getByTestId(`account-${name}-modal`)).toBeInViewport({ ratio: 1 });
      await expect(page.getByTestId(`account-${name}-submit`)).toBeInViewport({ ratio: 1 });
      await page.getByTestId(`account-${name}-modal-close`).click();
      await expect(page.getByTestId("account-menu")).toBeVisible();
    }
  });
}

test("the Persian UI leaves no English on Home or in the add dialog", async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 860 });
  await fixtureApi(page, { lang: "fa" });
  const english = async () =>
    page.evaluate(() => {
      const found = new Set();
      const walker = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
      for (let n = walker.nextNode(); n; n = walker.nextNode()) {
        const el = n.parentElement;
        if (!el || el.closest("script, style, .sr-only, [aria-hidden=true]") || !el.offsetParent) continue;
        const text = n.textContent.trim();
        // Three Latin letters in a row is a word; "$" and digits are not. The
        // letter T has its own check below.
        if (/[A-Za-z]{3,}/.test(text)) found.add(text);
      }
      return [...found];
    });

  await page.goto("/");
  await settle(page);
  // The app's name and the fixture's email address are not interface text.
  const allowed = new Set(["Holdings", "fixture@example.test"]);
  expect((await english()).filter((s) => !allowed.has(s))).toEqual([]);

  await page.getByTestId("tab-add-trade").click();
  await expect(page.getByTestId("add-transaction")).toBeVisible();
  // Two portfolios and none in scope: the portfolio is the first question.
  await page.locator("[data-testid^=add-transaction-portfolio-]").first().click();
  await page.getByTestId("add-transaction-category-gold").click();
  expect((await english()).filter((s) => !allowed.has(s))).toEqual([]);
});

// Persian says «تومان» for the T, which is five times as wide: every amount on
// the page, tables and phone cards included, has to hold the longer word.
const ledger = [
  { id: 1, account_id: 7, account_name: accounts[0].name, kind: "buy", asset_key: "emami_coin", asset_name: "Emami Coin", asset_name_fa: "سکه امامی", quantity: "3", unit_price_tomans: "168500000", unit_price_currency: "toman", value_tomans: "505500000", pnl_tomans: "22500000", occurred_at: new Date(today - 20 * DAY).toISOString() },
  { id: 2, account_id: 8, account_name: accounts[1].name, kind: "sell", asset_key: "kama_stock", asset_name: "Kama", asset_name_fa: "کاما", tse_symbol: "کاما", quantity: "250000", unit_price_tomans: "1650", unit_price_currency: "rial", value_tomans: "41250000", pnl_tomans: "-3250000", occurred_at: new Date(today - 9 * DAY).toISOString() },
  { id: 3, account_id: 7, account_name: accounts[0].name, kind: "deposit", amount_tomans: "1000000000", value_tomans: "1000000000", occurred_at: new Date(today - 40 * DAY).toISOString() },
];
const longLines = {
  ...benchmarks, requested_window_days: 400,
  series: Array.from({ length: 400 }, (_, i) => ({ x: `${iso(today - (399 - i) * DAY)}T00:00:00+00:00`, portfolio: line(i, 0.05), gold_18k_gram: line(i, 0.06), usd_cash: line(i, 0.03), euro_cash: line(i, 0.031), tse_index: line(i, 0.029) })),
};

for (const width of [393, 1280]) {
  test(`Persian amounts say تومان and fit at ${width}px, with the market over all time`, async ({ page }) => {
    await page.setViewportSize({ width, height: 860 });
    await fixtureApi(page, { lang: "fa" });
    const json = (body) => (route) => route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify(body) });
    await page.route("**/api/ledger/**", json(ledger));
    await page.route("**/api/analytics/benchmarks/**", json(longLines));
    for (const route of ["/", "/activity"]) {
      await page.goto(route);
      await settle(page);
      if (route === "/") {
        await expect(page.locator("[data-testid=home-market-period] button")).toHaveCount(5);
        await page.getByTestId("home-market-period").scrollIntoViewIfNeeded();
        const asked = page.waitForRequest((r) => r.url().includes("window=all"));
        await expect(page.getByTestId("home-market-period-all")).toBeInViewport({ ratio: 1 });
        await page.getByTestId("home-market-period-all").click();
        await asked;
        await expect(page.getByTestId("home-market-all")).toBeVisible();
      } else {
        await expect(page.getByTestId("ledger-pnl").first()).toContainText("تومان");
        // The desktop table scrolls inside its card, so the page width hides it.
        if (width === 1280) await expect(page.getByTestId("ledger-remove").first()).toBeInViewport({ ratio: 1 });
      }
      const text = await page.evaluate(() => document.body.innerText);
      expect(text).toContain("تومان");
      expect(text.match(/.*(?<![A-Za-z])T(?![A-Za-z]).*/g), `${route} still says T`).toBeNull();
      const { scrollWidth, offenders } = await overflow(page, width);
      expect(scrollWidth, `${route}: ${offenders.join("; ")}`).toBeLessThanOrEqual(width);
    }
  });
}

for (const width of [393, 1280]) {
  test(`Compare answers in Persian and fits at ${width}px, for purchases and for holdings`, async ({ page }) => {
    await page.setViewportSize({ width, height: 860 });
    await fixtureApi(page, { lang: "fa" });
    await page.goto("/compare");
    const card = page.getByTestId("beat");
    for (const question of ["bought", "held"]) {
      await page.getByTestId(`beat-question-${question}`).click();
      await expect(card.getByTestId("beat-answer")).toBeVisible();
      await expect(card.locator("canvas")).toBeVisible();
      expect((await card.innerText()).match(/[A-Za-z]{3,}/g), question).toBeNull();
      // The table scrolls inside its card, so the page width hides a cut-off column.
      const cut = await card.getByTestId("beat-table").evaluate((el) => el.offsetWidth - el.parentElement.clientWidth);
      expect(cut, `${question}: the table is cut off`).toBeLessThanOrEqual(0);
      const { scrollWidth, offenders } = await overflow(page, width);
      expect(scrollWidth, `${question}: ${offenders.join("; ")}`).toBeLessThanOrEqual(width);
    }
  });
}

test("the total stays on screen while the page scrolls, on every portfolio page", async ({ page }) => {
  await page.setViewportSize({ width: 393, height: 860 });
  await fixtureApi(page);
  for (const route of ROUTES) {
    await page.goto(route);
    await expect(page.getByTestId("worth-toman")).toHaveText(/1,572,500,000/);
    await settle(page);
    await page.evaluate(() => window.scrollTo(0, document.body.scrollHeight));
    await expect(page.getByTestId("worth-toman")).toBeInViewport({ ratio: 1 });
    await expect(page.getByTestId("worth-usd")).toBeInViewport({ ratio: 1 });
  }
});

test("the theme button repaints the charts already on screen", async ({ page }) => {
  await page.setViewportSize({ width: 1280, height: 900 });
  await page.emulateMedia({ colorScheme: "light" });
  await fixtureApi(page);
  await page.goto("/");
  await settle(page);
  // The darkest and lightest ink on the canvas: your own line is near black in
  // light mode and near white in dark mode.
  const lightest = () => page.locator("[data-testid=dashboard-trend] canvas").evaluate((c) => {
    const { data } = c.getContext("2d").getImageData(0, 0, c.width, c.height);
    let top = 0;
    for (let i = 0; i < data.length; i += 4) if (data[i + 3] > 250) top = Math.max(top, Math.min(data[i], data[i + 1], data[i + 2]));
    return top;
  });
  expect(await lightest()).toBeLessThan(240);
  await page.getByTestId("theme-toggle").click();
  await expect.poll(lightest).toBeGreaterThan(240);
});

test("the Alerts page and its form leave no English in Persian, and fit a phone", async ({ page }) => {
  const width = 393;
  await page.setViewportSize({ width, height: 860 });
  await fixtureApi(page, { lang: "fa" });
  await page.goto("/");
  await expect(page.getByTestId("alert-bell-count")).toHaveText("۹۹+");
  await page.getByTestId("alert-bell").click();
  await expect(page.getByTestId("alerts-message")).toHaveCount(3);
  await expect(page.getByTestId("alerts-table-row")).toHaveCount(4);
  expect(await latinWords(page)).toEqual([]);
  // A filing's title and date start on the right, like the line above them.
  for (const line of await page.getByTestId("alerts-message").first().locator("div.mt-0\\.5").all()) {
    expect(await line.evaluate((el) => getComputedStyle(el).unicodeBidi)).not.toBe("plaintext");
  }

  await page.getByTestId("alerts-new").click();
  for (const kind of ["price_above", "price_below", "daily_move", "filing"]) {
    await page.getByTestId("new-alert-kind").selectOption(kind);
    expect(await latinWords(page), kind).toEqual([]);
    const { scrollWidth, offenders } = await overflow(page, width);
    expect(scrollWidth, `${kind}: ${offenders.join("; ")}`).toBeLessThanOrEqual(width);
    await expect(page.getByTestId("new-alert-save")).toBeInViewport({ ratio: 1 });
  }
});

test("the Persian sign-in page leaves no English, and offers the language switch", async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 860 });
  // Signed out: the first page every visitor sees, and the one the
  // translation pass first missed because it only crawled signed-in pages.
  await page.addInitScript(() => localStorage.setItem("lang", "fa"));
  await page.route("**/api/**", (route) => {
    const path = new URL(route.request().url()).pathname;
    if (path === "/api/auth/registration/") {
      return route.fulfill({ status: 200, contentType: "application/json", body: '{"registration_open":true,"self_service_reset":true}' });
    }
    return route.fulfill({ status: 401, contentType: "application/json", body: '{"detail":"Authentication credentials were not provided."}' });
  });
  await page.goto("/login");
  await expect(page.getByTestId("auth-email-input")).toBeVisible();
  await expect(page.getByTestId("lang-toggle")).toBeVisible();
  for (const mode of ["auth-toggle-login", "auth-toggle-register"]) {
    await page.getByTestId(mode).click();
    const english = await page.evaluate(() => {
      const found = new Set();
      const walker = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
      for (let n = walker.nextNode(); n; n = walker.nextNode()) {
        const el = n.parentElement;
        if (!el || el.closest("script, style, .sr-only, [aria-hidden=true]") || !el.offsetParent) continue;
        if (/[A-Za-z]{3,}/.test(n.textContent)) found.add(n.textContent.trim());
      }
      for (const el of document.querySelectorAll("input[placeholder]")) {
        const v = el.getAttribute("placeholder");
        if (/[A-Za-z]{3,}/.test(v) && !v.includes("@")) found.add(v);
      }
      return [...found];
    });
    // The app's name; "EN" (two letters) is the switch back.
    expect(english.filter((s) => s !== "Holdings"), mode).toEqual([]);
  }
});

// The anti-robot field used to sit 10,000 px to the left, which a right-to-left
// page can scroll to: the Persian form opened off screen on a phone.
for (const lang of ["fa", "en"]) {
  for (const width of [393, 1280]) {
    test(`/signup is exactly as wide as a ${width}px window (${lang})`, async ({ page }) => {
      await page.setViewportSize({ width, height: 850 });
      await page.addInitScript((l) => localStorage.setItem("lang", l), lang);
      await page.route("**/api/**", (route) =>
        route.fulfill({ status: 200, contentType: "application/json", body: '{"registration_open":true,"self_service_reset":true}' }));
      await page.goto("/signup");
      const trap = page.locator("#auth-website");
      await expect(trap).toHaveAttribute("tabindex", "-1");
      const [pageWidth, windowWidth] = await page.evaluate(() => [document.documentElement.scrollWidth, document.documentElement.clientWidth]);
      expect(pageWidth).toBe(windowWidth);
      await expect(page.getByTestId("auth-email-input")).toBeInViewport();
    });
  }
}

test("switching language on an open page re-renders all of its text", async ({ page }) => {
  await page.setViewportSize({ width: 1440, height: 900 });
  await fixtureApi(page, { lang: "en" });
  await page.route("**/api/research/**", (route) =>
    route.fulfill({ status: 200, contentType: "application/json", body: "[]" })
  );
  await page.goto("/research?view=companies");
  await expect(page.getByTestId("research-section-companies")).toHaveText("Companies");
  await page.getByTestId("lang-toggle").click();
  await expect(page.locator("html")).toHaveAttribute("dir", "rtl");
  await expect(page.getByTestId("research-section-companies")).not.toHaveText("Companies");
});

test("a portfolio emptied to zero keeps its history; a new one gets the first-step card", async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 860 });
  await fixtureApi(page);
  await page.addInitScript(() => localStorage.setItem("lattice_active_account", "7"));
  const empty = { ...valuation, total: "0", cash_tomans: "0", items: [], hidden_items: [], accounts: [] };
  let past = series;
  await page.route("**/api/valuation/**", (route) =>
    route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify(empty) })
  );
  await page.route("**/api/snapshots/**", (route) =>
    route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify({ basis: "nominal_toman", series: past, trades: [] }) })
  );
  await page.goto("/");
  await expect(page.getByTestId("dashboard-trend")).toBeVisible();
  await expect(page.getByTestId("dashboard-empty-portfolio")).toHaveCount(0);

  past = [{ date: iso(today), total: "0", is_estimated: false }];
  await page.reload();
  await expect(page.getByTestId("dashboard-empty-portfolio")).toBeVisible();
});

/** Latin words a reader can see. The app's name is the one allowed. */
const latinWords = (page) =>
  page.evaluate(() => {
    const found = new Set();
    const walker = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
    for (let n = walker.nextNode(); n; n = walker.nextNode()) {
      const el = n.parentElement;
      if (!el || el.closest("script, style, .sr-only, [aria-hidden=true]") || !el.offsetParent) continue;
      if (/[A-Za-z]{3,}/.test(n.textContent)) found.add(n.textContent.trim());
    }
    return [...found].filter((s) => s !== "Holdings");
  });

test.describe("a stranger's first visit", () => {
  test.use({ storageState: { cookies: [], origins: [] } });

  const closed = (page, seen = []) =>
    page.route("**/api/**", (route) => {
      const path = new URL(route.request().url()).pathname;
      seen.push(path);
      return path === "/api/auth/registration/"
        ? route.fulfill({ status: 200, contentType: "application/json", body: '{"registration_open":false,"self_service_reset":false,"contact_email":"","demo_open":true}' })
        : route.fulfill({ status: 401, contentType: "application/json", body: "{}" });
    });

  test("opens in Persian with no request for a session, and no sign-up button", async ({ page }) => {
    const seen = [];
    await closed(page, seen);
    await page.setViewportSize({ width: 393, height: 852 });
    await page.goto("/");
    await expect(page.getByTestId("landing")).toBeVisible();
    await expect(page.locator("html")).toHaveAttribute("dir", "rtl");
    await expect(page.getByTestId("landing-registration")).not.toBeEmpty();
    await expect(page.getByTestId("landing-signup")).toHaveCount(0);
    expect(seen).not.toContain("/api/token/refresh/");
    expect(await latinWords(page)).toEqual([]);

    await page.getByTestId("lang-toggle").click();
    await expect(page.locator("html")).toHaveAttribute("dir", "ltr");
    await expect(page.getByTestId("landing-signin")).toHaveText("Sign in");
  });

  test("draws the page while the server never answers", async ({ page }) => {
    await page.route("**/api/**", () => {}); // held open for good
    await page.goto("/");
    await expect(page.getByTestId("landing-signin")).toBeVisible();
  });

  test("an ended session is asked about once, not on every visit", async ({ page }) => {
    const seen = [];
    await closed(page, seen);
    await page.goto("/login");
    await page.evaluate(() => localStorage.setItem("lattice_session", "1"));
    await page.goto("/");
    await expect(page.getByTestId("landing")).toBeVisible();
    expect(seen).toContain("/api/token/refresh/");
    seen.length = 0;
    await page.reload();
    await expect(page.getByTestId("landing")).toBeVisible();
    expect(seen).not.toContain("/api/token/refresh/");
  });

  test("the example says what it is, offers no way to add, and fits a phone", async ({ page }) => {
    const width = 393;
    await page.setViewportSize({ width, height: 852 });
    await page.route("**/api/**", (route) => {
      const path = new URL(route.request().url()).pathname;
      const body = path === "/api/auth/demo/" ? { access: "demo" }
        : path === "/api/auth/registration/" ? { registration_open: false, demo_open: true }
          : path === "/api/auth/me/" ? { ...respond(path), is_demo: true } : respond(path);
      return route.fulfill({ status: body === null ? 503 : 200, contentType: "application/json", body: JSON.stringify(body) });
    });
    await page.goto("/");
    await page.getByTestId("landing-demo").click();
    await expect(page.getByTestId("demo-banner")).toBeVisible();
    await settle(page);
    for (const id of ["tab-add-trade", "header-add-trade", "scope-account-new", "user-email"]) {
      await expect(page.getByTestId(id)).toHaveCount(0);
    }
    const { scrollWidth, offenders } = await overflow(page, width);
    expect(scrollWidth, offenders.join("; ")).toBeLessThanOrEqual(width);
    expect(await page.evaluate(() => localStorage.getItem("lattice_session"))).toBeNull();

    await page.reload(); // still in the example
    await page.getByTestId("demo-exit").click();
    await expect(page.getByTestId("landing")).toBeVisible();
  });

  for (const width of WIDTHS) {
    test(`the public page fits ${width}px in both languages`, async ({ page }) => {
      await closed(page);
      await page.setViewportSize({ width, height: 860 });
      await page.goto("/");
      for (const dir of ["rtl", "ltr"]) {
        await expect(page.locator("html")).toHaveAttribute("dir", dir);
        const { scrollWidth, offenders } = await overflow(page, width);
        expect(scrollWidth, `${dir}: ${offenders.join("; ")}`).toBeLessThanOrEqual(width);
        if (dir === "rtl") await page.getByTestId("lang-toggle").click();
      }
    });
  }
});
