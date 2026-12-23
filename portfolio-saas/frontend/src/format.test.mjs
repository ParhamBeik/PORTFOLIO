// Unit test: tests pure mathematical and string formatting logic in isolation,
// the fast base of the testing pyramid, ensuring display consistency without browser overhead.

import test from "node:test";
import assert from "node:assert/strict";
import {
  num,
  toman,
  rial,
  money,
  unitPrice,
  holdingUnitPrice,
  priceStatus,
  pct,
  tomanCompact,
  pctShare,
  signedPct,
  signedToman,
  indexPoint,
  date,
  exactPrice,
  monthTicks,
  perSqm,
} from "./format.js";
import { loadDictionary, setLang, translate } from "./i18n.js";

await loadDictionary();

test("num formatters handle valid and invalid numbers gracefully", () => {
  assert.equal(num(1234.567, 2), "1,234.57");
  assert.equal(num(0), "0");
  assert.equal(num(null), "—");
  assert.equal(num(undefined), "—");
  assert.equal(num(""), "—");
  assert.equal(num("not_a_number"), "—");
});

test("toman and rial format with correct currency suffixes", () => {
  assert.equal(toman(50000), "\u206650,000\u00a0T\u2069");
  assert.equal(toman(0), "\u20660\u00a0T\u2069");
  assert.equal(toman(null), "—");

  assert.equal(rial(500000), "\u2066500,000 ﷼\u2069");
  assert.equal(rial(null), "—");
});

test("money formats across currency bases", () => {
  assert.equal(money(12500, "nominal_toman"), "\u206612,500\u00a0T\u2069");
  assert.equal(money(12500, "real_toman"), "\u206612,500\u00a0T\u2069");
  assert.equal(money(1250.5, "usd_denominated"), "\u2066$1,250.50\u2069");
  assert.equal(money(1250.5, "usdt_denominated"), "\u20661,250.50 USDT\u2069");
  assert.equal(money(null, "usd_denominated"), "—");
});

test("unitPrice formats TSE quotes as rial and others as toman, with USD sub-unit precision", () => {
  assert.equal(unitPrice(3000, "rial", "nominal_toman"), "\u20663,000 ﷼\u2069");
  assert.equal(unitPrice(300, "toman", "nominal_toman"), "\u2066300\u00a0T\u2069");

  // USD basis: sub-unit share prices (< 1) keep up to 6 decimals
  assert.equal(unitPrice(0.046348, "rial", "usd_denominated"), "\u2066$0.046348\u2069");
  // Greater than $1 keeps 2 decimals
  assert.equal(unitPrice(154.2, "rial", "usd_denominated"), "\u2066$154.20\u2069");
});

test("unitPrice never rounds a real, tiny price to zero", () => {
  assert.equal(unitPrice(0.4123, "toman"), "\u20660.4123\u00a0T\u2069");
  assert.equal(unitPrice(53.4, "toman"), "\u206653.4\u00a0T\u2069");
  assert.equal(unitPrice(12.5, "rial", "real_toman"), "\u206612.5 ﷼\u2069");
  assert.equal(unitPrice(0.0000087654, "toman", "usd_denominated"), "\u2066$0.0000087654\u2069");
  assert.equal(unitPrice(0.0000087654, "toman", "usdt_denominated"), "\u20660.0000087654 USDT\u2069");
  // A real zero and a missing price keep their own faces.
  assert.equal(unitPrice(0, "toman"), "\u20660\u00a0T\u2069");
  assert.equal(unitPrice(null, "toman"), "—");
});

test("holdingUnitPrice reads the right field, in the row's basis, and never prints a false zero", () => {
  const stock = { unit_price: 3000, unit_price_currency: "rial" };
  assert.equal(holdingUnitPrice(stock, "nominal_toman"), "\u20663,000 ﷼\u2069");
  // A house's own unit_price is not its price; the per-m² field is.
  const house = { is_house: true, unit_price: 7, price_per_sqm_tomans: "100000000", unit_price_currency: "toman" };
  assert.equal(holdingUnitPrice(house, "nominal_toman"), "\u2066\u2066100,000,000\u00a0T\u2069 / m²\u2069");
  assert.equal(holdingUnitPrice({ ...house, price_per_sqm_tomans: 1000 }, "usd_denominated"), "\u2066\u2066$1,000.00\u2069 / m²\u2069");
  for (const missing of [null, undefined, 0, "0"]) {
    assert.equal(holdingUnitPrice({ ...stock, unit_price: missing }, "nominal_toman"), "—");
    assert.equal(holdingUnitPrice({ ...house, price_per_sqm_tomans: missing }, "nominal_toman"), "—");
  }
});

test("pct converts fractions to formatted percentage strings", () => {
  assert.equal(pct(0.12), "12%");
  assert.equal(pct(0.1234, 2), "12.34%");
  assert.equal(pct(0), "0%");
  assert.equal(pct(null), "—");
});

test("signed formatters add + prefix to positive numbers only", () => {
  assert.equal(signedPct(0.05), "\u2066+5%\u2069");
  assert.equal(signedPct(-0.05), "\u2066-5%\u2069");
  assert.equal(signedPct(0), "\u20660%\u2069");

  assert.equal(signedToman(1000), "\u2066+1,000\u00a0T\u2069");
  assert.equal(signedToman(-1000), "\u2066-1,000\u00a0T\u2069");
});

test("indexPoint formats unitless rebased series points", () => {
  assert.equal(indexPoint(100), "100");
  assert.equal(indexPoint(130.45), "130.5");
  assert.equal(indexPoint(null), "—");
});

test("Persian mode: Jalali dates, Persian digits for counts, context keys", () => {
  assert.equal(translate("Amount|quantity", "en"), "Amount");
  assert.equal(translate("Amount|quantity", "fa"), "تعداد");
  assert.equal(translate("Step {n} of {of}", "fa", { n: 1, of: 5 }), "مرحله ۱ از ۵");
  assert.equal(translate("Step {n} of {of}", "en", { n: 1, of: 5 }), "Step 1 of 5");
  setLang("fa");
  try {
    assert.equal(date("2026-07-20T08:00:00Z"), "۲۹ تیر ۱۴۰۵");
    // Every formatter, not one card: digits, separators, percent, signs.
    assert.equal(num(1234567.5), "۱٬۲۳۴٬۵۶۷٫۵");
    assert.equal(pct(0.125), "۱۲٫۵٪");
    assert.equal(toman(1500000), "\u2067\u2066۱٬۵۰۰٬۰۰۰\u2069\u00a0تومان\u2069");
    assert.equal(signedPct(-0.02), "\u2066-۲٪\u2069");
    assert.equal(tomanCompact(1500000000), "۱٫۵ میلیارد");
    assert.equal(num(null), "—");
  } finally {
    setLang("en");
  }
  assert.equal(date("2026-07-20T08:00:00Z"), "20 Jul 2026");
});

test("Persian amounts say تومان, right to left, and Rial stays Rial", () => {
  setLang("fa");
  try {
    const amount = (digits, unit) => `\u2067\u2066${digits}\u2069\u00a0${unit}\u2069`;
    assert.equal(money(12500, "nominal_toman"), amount("۱۲٬۵۰۰", "تومان"));
    assert.equal(unitPrice(0.4123, "toman"), amount("۰٫۴۱۲۳", "تومان"));
    assert.equal(exactPrice("1234.5000", "toman"), amount("۱٬۲۳۴٫۵", "تومان"));
    // The sign stays with the digits, on their left.
    assert.equal(signedToman(1000), amount("+۱٬۰۰۰", "تومان"));
    assert.equal(signedToman(-1000), amount("-۱٬۰۰۰", "تومان"));
    assert.equal(rial(3000), amount("۳٬۰۰۰", "﷼"));
    assert.equal(unitPrice(12.5, "rial"), amount("۱۲٫۵", "﷼"));
    assert.equal(exactPrice(1650.5, "rial"), amount("۱٬۶۵۰٫۵", "﷼"));
    assert.equal(perSqm(1000), `\u2067${amount("۱٬۰۰۰", "تومان")} / m²\u2069`);
    // A foreign amount is untouched.
    assert.equal(money(5, "usd_denominated"), "\u2066$۵٫۰۰\u2069");
  } finally {
    setLang("en");
  }
});

test("a long Persian axis names months where they begin, with the year only where it changes", () => {
  // 400 days from 1 Dey 1404 to early Bahman 1405.
  const days = Array.from({ length: 400 }, (_, i) => new Date(Date.UTC(2025, 11, 22) + i * 86400000).toISOString());
  assert.equal(monthTicks(days, 3), null); // English keeps its own ticks
  setLang("fa");
  try {
    const few = [...monthTicks(days, 3)];
    assert.equal(few.length, 3);
    assert.deepEqual(few.map(([, label]) => label), ["بهمن\n۱۴۰۴", "خرداد\n۱۴۰۵", "مهر"]);
    assert.equal(date(days[few[0][0]]), "۱ بهمن ۱۴۰۴");
    assert.ok(monthTicks(days, 7).size <= 7);
    assert.equal(monthTicks(days.slice(0, 40), 7), null); // one month start is not an axis
    assert.equal(monthTicks(["last_close", "now"], 7), null);
  } finally {
    setLang("en");
  }
});

test("a tiny but real share reads <0.1%, never 0%", () => {
  assert.equal(pctShare(0.00015), "<0.1%");
  assert.equal(pctShare(0), "0%");
  assert.equal(pctShare(0.25), "25%");
  assert.equal(pctShare(null), "—");
});

test("a live price on a shut market reads as its last close", () => {
  const markets = [{ market: "stocks", open: false }, { market: "gold_fx", open: true }];
  assert.equal(priceStatus({ quality_status: "live", class: "Stock", symbol: "کاما" }, markets), "Last close");
  assert.equal(priceStatus({ quality_status: "live", class: "Gold" }, markets), "Live");
  assert.equal(priceStatus({ quality_status: "stale", class: "Stock" }, markets), "Stale");
});
