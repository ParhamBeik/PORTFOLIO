// Formatters. One convention, enforced by signature:
//
//   PERCENTAGES TRAVEL AS FRACTIONS. `pct(0.12)` → "12.0%".
//
// The old `fmtPct` took 0–100, so every call site wrote `fmtPct(v * 100)` and a
// payload that was already percent-scale looked identical to one that wasn't.
// The API is fractions almost everywhere (weights, sharpe, twr, xirr, metrics);
// the lone exception is `rebalance_trades[].delta_weight_pct`, converted at its
// single point of use.
//
// Money is Toman. The backend serializes Decimals as strings — Number() them.

import { currentLang, localDigits, translate } from "./i18n.js";
import { JALALI_MONTHS, jalaliLabel, toJalali } from "./jalali.js";

/** User-facing performance metric names (API fields remain twr / xirr). */
export const perfLabel = {
  twr: "Portfolio return",
  xirr: "Personal return",
};

export const PERF_UNLOCK_HINT =
  "Record opening balances on the Ledger page to unlock return metrics.";

const nf = (max) => ({ maximumFractionDigits: max });
const bad = (n) => n === null || n === undefined || n === "" || isNaN(Number(n));

export const num = (n, d = 2) =>
  bad(n) ? "—" : localDigits(Number(n).toLocaleString("en-US", nf(d)));

// A number followed by a Latin unit, in a right-to-left page: the space between a
// digit and a letter takes the page's direction, so "30,702,452,972 T" drew as
// "T 30,702,452,972". LRI…PDI keeps the amount one left-to-right unit.
const ltr = (text) => "\u2066" + localDigits(text) + "\u2069";

/**
 * Iranian money: the digits and the unit after them. Every Toman and Rial amount
 * is written here. English says "T"; Persian says the word, and a word reads from
 * the right, so there the whole amount is one right-to-left piece (RLI) around
 * digits that keep their sign on the left.
 */
const iranian = (digits, unit = "toman") => {
  if (currentLang() !== "fa") return ltr(digits + (unit === "rial" ? " ﷼" : "\u00a0T"));
  return `\u2067${ltr(digits)}\u00a0${unit === "rial" ? "﷼" : "تومان"}\u2069`;
};

export const toman = (n) =>
  bad(n) ? "—" : iranian(Number(n).toLocaleString("en-US", nf(0)));

// ﷼ is a strong right-to-left character, so whatever follows it in the same
// line is laid out right-to-left too: the watchlist printed "9,190 ﷼ ·
// 1405-07-22" as "22-07-1405". LRI…PDI isolates the amount so it cannot
// reorder its neighbours.
export const rial = (n) =>
  bad(n) ? "—" : iranian(Number(n).toLocaleString("en-US", nf(0)), "rial");

/**
 * Money in the basis the user picked, which is NOT always Toman.
 *
 * The API converts the figures; only the label was left behind, so a portfolio
 * switched to USD read "167,579 T" and a $1 note priced at "1 T". Toman rounds to
 * whole units because a single Toman is noise; the foreign bases keep cents,
 * where rounding to the unit is a visible 0.5% error on a small holding.
 */
const BASIS_MONEY = {
  nominal_toman: toman,
  real_toman: toman,
  usd_denominated: (v) => ltr("$" + v.toLocaleString("en-US", { minimumFractionDigits: 2, maximumFractionDigits: 2 })),
  usdt_denominated: (v) => ltr(v.toLocaleString("en-US", { minimumFractionDigits: 2, maximumFractionDigits: 2 }) + " USDT"),
};

export const money = (n, basis) =>
  bad(n) ? "—" : (BASIS_MONEY[basis] || BASIS_MONEY.nominal_toman)(Number(n));

/**
 * A price in the unit it was given in ("toman" or "rial"), with every decimal it
 * has. An alert set at 1,234.5 must not be shown as 1,235.
 */
export const exactPrice = (n, unit) =>
  bad(n) ? "—" : iranian(num(n, 4), unit);

// Decimals that keep `significant` digits of a small number, never fewer than `min`.
const fractionDigits = (v, significant, min) =>
  Math.min(20, Math.max(min, significant - 1 - Math.floor(Math.log10(Math.abs(v)))));

/**
 * A unit price in whatever currency the server says it is quoted in.
 *
 * A TSE quote is Rial and is shown that way on purpose (`holding_value_to_toman`
 * divides the product, never the price). Everything else is Toman. Suffixing
 * every price " T" made `quantity x price` come out ten times the Toman `value`
 * printed beside it, so the currency has to come from the payload's
 * `unit_price_currency` rather than from the asset class or the magnitude.
 */
export const unitPrice = (n, currency, basis = "nominal_toman") => {
  // Under a foreign basis the server has already converted the quote, so the
  // Rial/Toman distinction no longer applies -- it is dollars either way.
  if (basis === "usd_denominated" || basis === "usdt_denominated") {
    const v = Number(n);
    // Two decimals is right for a $154 coin and wrong for a 4.6-cent share: a
    // TSE stock converted to dollars rounds $0.046348 to "$0.05", and the 100,000
    // shares beside it turn that 8% into $5,000 against a value column reading
    // $4,634.78. Columns that do not multiply out is the very complaint the
    // Rial/Toman labelling was added to answer, so a sub-unit price keeps enough
    // digits to survive the quantity it is multiplied by.
    if (!bad(v) && v !== 0 && Math.abs(v) < 1) {
      const digits = v.toLocaleString("en-US", {
        minimumFractionDigits: 2,
        // A coin worth a millionth of a dollar printed "$0.00" at a flat six.
        maximumFractionDigits: fractionDigits(v, 5, 6),
      });
      return ltr(basis === "usd_denominated" ? "$" + digits : digits + " USDT");
    }
    return money(n, basis);
  }
  // Same rule for Iranian money: a coin quoted at 0.4 Toman is not "0 T".
  if (!bad(n) && Number(n) !== 0 && Math.abs(Number(n)) < 100) {
    const digits = Number(n).toLocaleString("en-US", nf(fractionDigits(Number(n), 4, 2)));
    return iranian(digits, currency);
  }
  return currency === "rial" ? rial(n) : toman(n);
};

/** @param {number} f fraction, e.g. 0.12 → "12.0%" */
export const pct = (f, d = 1) =>
  bad(f) ? "—" : localDigits((Number(f) * 100).toLocaleString("en-US", nf(d)) + "%");

/** Like pct, but a real, tiny share reads "<0.1%" rather than "0%". */
export const pctShare = (f, d = 1) => {
  if (bad(f)) return "—";
  const floor = 0.5 / 10 ** (d + 2);
  return Number(f) > 0 && Number(f) < floor ? localDigits(`<${(floor * 2 * 100).toFixed(d)}%`) : pct(f, d);
};

// The sign goes inside the left-to-right run: outside it, a Persian page drew
// "23,200,000 T+" and "5%+". An amount in Persian holds that run inside a
// right-to-left one, so the sign joins the first run found, not the outside.
const signed = (fn) => (v) => {
  if (bad(v)) return "—";
  const text = fn(v);
  const run = text.includes("\u2066") ? text : ltr(text);
  return Number(v) > 0 ? run.replace("\u2066", "\u2066+") : run;
};

/**
 * The stored decimal written as the shortest string meaning the same number.
 *
 * The API serializes Decimals verbatim, so four coins arrive as "4.000000" and
 * seeded the editor with six meaningless decimals on a row whose spinner steps
 * by one — the box contradicted the column beside it, which printed "4".
 * Trimming is string-level on purpose: sending a large Toman price through
 * Number() to tidy it is how precision gets lost.
 */
export const trimZeros = (v) => {
  const s = String(v);
  return s.includes(".") ? s.replace(/\.?0+$/, "") : s;
};

export const signedPct = signed(pct);
export const signedToman = signed(toman);

/**
 * A rebased index point: unitless by construction, so it must not carry the
 * Toman suffix. 100 is the window's start; 130 means up 30%.
 */
export const indexPoint = (n) => (bad(n) ? "—" : num(n, 1));

// B/M/K mean nothing to a Persian reader; the words do.
const compactMark = (k) =>
  currentLang() === "fa" ? { B: " میلیارد", M: " میلیون", K: " هزار" }[k] : k;

/** Compact Toman for chart axes so ticks stay readable. */
export function tomanCompact(n, digits = 1) {
  if (bad(n)) return "—";
  const v = Number(n);
  const a = Math.abs(v);
  if (a >= 1e9) return localDigits((v / 1e9).toFixed(digits)) + compactMark("B");
  if (a >= 1e6) return localDigits((v / 1e6).toFixed(digits)) + compactMark("M");
  if (a >= 1e3) return localDigits((v / 1e3).toFixed(0)) + compactMark("K");
  return localDigits(String(Math.round(v)));
}

/**
 * Compact money for chart axes, in the basis the points are actually in.
 *
 * `tomanCompact` is unconditional, so a chart of a portfolio switched to USD
 * drew converted dollars against a Toman axis and a "T" tooltip — the same
 * relabelling gap that was closed on the total and the holdings rows. Foreign
 * bases keep two decimals below a thousand, where a $154.54 coin rounding to
 * "155" is a visible error rather than noise.
 */
export function moneyCompact(n, basis = "nominal_toman", digits = 1) {
  if (bad(n)) return "—";
  const foreign = basis === "usd_denominated" || basis === "usdt_denominated";
  if (!foreign) return tomanCompact(n, digits);
  const v = Number(n);
  const a = Math.abs(v);
  const mark = basis === "usd_denominated" ? "$" : "";
  const tail = basis === "usdt_denominated" ? " USDT" : "";
  if (a >= 1e9) return mark + localDigits((v / 1e9).toFixed(digits)) + compactMark("B") + tail;
  if (a >= 1e6) return mark + localDigits((v / 1e6).toFixed(digits)) + compactMark("M") + tail;
  if (a >= 1e3) return mark + localDigits((v / 1e3).toFixed(digits)) + compactMark("K") + tail;
  return money(v, basis);
}

/**
 * Decimals a compact axis needs so neighbouring ticks never print the same
 * label. A flat 1.43B portfolio gets ticks 20M apart, and at one decimal every
 * one of them read "1.4B".
 */
export function compactAxisDigits(max, interval) {
  const a = Math.abs(Number(max));
  const scale = a >= 1e9 ? 1e9 : a >= 1e6 ? 1e6 : a >= 1e3 ? 1e3 : 1;
  const step = Number(interval) / scale;
  if (!(step > 0) || !Number.isFinite(step)) return 1;
  return Math.min(3, Math.max(1, Math.ceil(-Math.log10(step) - 1e-9)));
}

// Tehran wall clock — the backend stores UTC, the reader is in Iran. A Persian
// reader gets the Persian calendar, month names and digits: chart axes read "Sept 30, Oct 06" in Persian mode.
const dtf = (opts) => ({ format: (d) => localDigits(formatter(opts).format(d)) });
const formatter = (opts) =>
  currentLang() === "fa"
    ? new Intl.DateTimeFormat("fa-IR-u-ca-persian-nu-latn", {
        timeZone: "Asia/Tehran",
        ...opts,
        // "7 آبان", as `jalaliLabel` writes it, not "07 آبان" beside it.
        ...(opts.day ? { day: "numeric" } : {}),
      })
    : new Intl.DateTimeFormat("en-GB", { timeZone: "Asia/Tehran", ...opts });

export function date(iso) {
  const d = new Date(iso);
  if (!iso || isNaN(d)) return "—";
  // A Persian reader dates everything on the Persian calendar.
  if (currentLang() === "fa") return jalaliLabel(toJalali(d));
  return dtf({ year: "numeric", month: "short", day: "2-digit" }).format(d);
}

/**
 * The same instant on the calendar the reader keeps: "7 Shahrivar 1405".
 *
 * Entries are dated on a Persian calendar when they are recorded, so they are
 * read back on one. `dateTime` stays for the hover, where the Gregorian date and
 * the time of day still answer "which of these two came first".
 */
export function jalaliDate(iso) {
  const d = new Date(iso);
  if (!iso || isNaN(d)) return "—";
  return jalaliLabel(toJalali(d));
}

export function dateTime(iso) {
  const d = new Date(iso);
  if (!iso || isNaN(d)) return "—";
  return dtf({
    year: "numeric",
    month: "short",
    day: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
    hour12: false,
  }).format(d);
}

/** Short axis tick: "04 Mar" for near ranges, "2026-03" for long ones. */
export const dateTick = (iso, long = false) => {
  const d = new Date(iso);
  if (!iso || isNaN(d)) return "";
  return long
    ? dtf({ year: "numeric", month: "2-digit" }).format(d).replace("/", "-")
    : dtf({ month: "short", day: "2-digit" }).format(d);
};

/**
 * Month names for a long Persian time axis: Map of point index -> label. English
 * keeps `dateTick`, and so does a span with fewer than two month starts (null).
 *
 * A name stands where its month begins, at most `most` of them, evenly apart. The
 * year goes on a second line, only on the first name and where it changes: beside
 * the month it made every label too wide for a phone.
 */
export function monthTicks(days, most) {
  if (currentLang() !== "fa" || !days?.length || days.some((d) => isNaN(new Date(d)))) return null;
  const at = days.map((d) => toJalali(d));
  const starts = at
    .map((_, i) => i)
    // A name at the right edge would be cut in half.
    .filter((i) => i > 0 && at[i].jm !== at[i - 1].jm && i < days.length * 0.95);
  if (starts.length < 2) return null;
  const step = Math.ceil(starts.length / most);
  let year = null;
  return new Map(starts.filter((_, n) => n % step === 0).map((i) => {
    const { jy, jm } = at[i];
    const label = translate(JALALI_MONTHS[jm - 1]) + (jy === year ? "" : `\n${localDigits(String(jy))}`);
    year = jy;
    return [i, label];
  }));
}

/** Reason codes and enum values arrive snake_case; render them readably. */
/** Time-series charts: show time when the span is short, month when long. */
export function trendAxisTick(iso, spanMs) {
  const d = new Date(iso);
  if (!iso || isNaN(d)) return "";
  const twoDays = 2 * 86400000;
  const sixtyDays = 60 * 86400000;
  if (spanMs <= twoDays) {
    return dtf({ month: "short", day: "2-digit", hour: "2-digit", minute: "2-digit", hour12: false }).format(d);
  }
  if (spanMs <= sixtyDays) {
    return dtf({ month: "short", day: "2-digit" }).format(d);
  }
  return dtf({ year: "numeric", month: "short" }).format(d);
}

// Status codes and asset classes reach the screen through this, so it is also
// where they are translated: "stale" -> "Stale" -> its Persian entry.
export const humanize = (code) =>
  !code ? "" : translate(String(code).replaceAll("_", " ").replace(/^./, (c) => c.toUpperCase()));

/**
 * A sentence the API wrote, in the reader's language when we know it. Fixed
 * sentences are dictionary entries; the few that carry a number are matched
 * here and re-filled, so the number survives the translation.
 */
const IMPORT_FIELD = { quantity: "quantity", amount_tomans: "amount", unit_price_tomans: "unit price" };
const IMPORT_RULE = {
  "is required": "Enter the {field}.",
  "must be a number": "The {field} must be a number.",
  "must be positive": "The {field} must be more than zero.",
  "must be positive or zero": "The {field} cannot be negative.",
};
const SERVER_PATTERNS = [
  [/^Request failed \(\d+\)\.$/, "Something went wrong on our side. Please try again."],
  [/^Request was throttled/, "Too many requests. Wait a moment and try again."],
  [/^Statistical Center of Iran annual CPI releases, verified through (\d+); ([\d/]+) are our own estimate at (\d+%)\/year, not a published figure$/,
    "Statistical Center of Iran figures through {n}; {b} is our own estimate at {c} a year."],
  [/^Statistical Center of Iran annual CPI releases, verified through (\d+)$/, "Statistical Center of Iran figures through {n}."],
  [/^Complete an opening baseline/, "Add what this portfolio holds to start measuring."],
  [/^external_id already exists\.$/, "This row's reference is already in your history."],
  [/^Unknown asset_key: (.+)\.$/, "Unknown asset code: {n}."],
  [/^You have reached the limit of (\d+) alerts/, "You have reached the limit of {n} alerts. Delete one you no longer need."],
  [/^CSV headers must be exactly/, "The column headers do not match. Start from the template."],
  // "day(s)" read as unfinished; the count picks the word.
  [/^Performance available after (\d+) more day\(s\) of tracking\.$/, (n) =>
    n === "1" ? "Performance available after 1 more day of tracking." : "Performance available after {n} more days of tracking."],
];
export function serverText(text) {
  if (typeof text !== "string") return text;
  for (const [re, key] of SERVER_PATTERNS) {
    const m = text.match(re);
    // A count takes Persian digits only as a number (i18n.js `fill`).
    if (m) return translate(typeof key === "function" ? key(m[1]) : key, undefined, { n: /^\d+$/.test(m[1]) ? Number(m[1]) : m[1], b: localDigits(m[2]), c: localDigits(m[3]) });
  }
  const field = text.match(/^(quantity|amount_tomans|unit_price_tomans) (is required|must be a number|must be positive or zero|must be positive)\.$/);
  if (field) return translate(IMPORT_RULE[field[2]], undefined, { field: translate(IMPORT_FIELD[field[1]]) });
  return translate(text);
}

/** Relative-age label for a freshness timestamp measured in seconds, e.g. "1h 44m ago". */
export function ago(seconds) {
  if (bad(seconds)) return "—";
  const s = Math.max(0, Math.round(Number(seconds)));
  // Whole phrases with placeholders, so Persian can order them its own way.
  if (s < 60) return translate("just now");
  const m = Math.floor(s / 60);
  if (m < 60) return translate("{m}m ago", undefined, { m });
  const h = Math.floor(m / 60);
  if (h < 24) {
    const remM = m % 60;
    return remM
      ? translate("{h}h {m}m ago", undefined, { h, m: remM })
      : translate("{h}h ago", undefined, { h });
  }
  const d = Math.floor(h / 24);
  return translate("{d}d ago", undefined, { d });
}

/**
 * Prefer the Persian name — that is how TSE symbols are recognized.
 *
 * The ticker comes first for a stock: `name_fa` holds the REGISTERED COMPANY
 * name ("گسترش‌سرمایه‌گذاری‌ایران‌خودرو"), which nobody uses and which is long
 * enough to break a table row, while `tse_symbol` holds what the owner
 * actually calls it ("خگستر"). Mirrors `Holding.label` on the server, so the
 * catalog pickers and the holdings rows print the same string.
 */
export const assetLabel = (a) =>
  a?.tse_symbol || a?.name_fa || a?.name || a?.key || "—";

/**
 * What to call a row in the catalog picker.
 *
 * Crypto reads the other way round from everything else. The provider's coin
 * feed carries no symbol field at all — the ingest keys those rows on `name_en`,
 * so the row's `symbol` IS the English name of the coin and its `name` is the
 * Persian one. A Persian ticker is how a share is recognized; a coin is known as
 * Bitcoin, not as بیت کوین, so the two are not labelled by the same rule.
 */
export const catalogLabel = (a) =>
  a?.asset_class === "Crypto" ? a?.symbol || a?.name || a?.key || "—" : assetLabel(a);

/** The row's other name, for a hover. Empty when it would only repeat the label. */
export const nativeName = (a) => {
  const other = a?.name_fa || a?.name || "";
  return other === catalogLabel(a) ? "" : other;
};

/**
 * What to call one row of someone's portfolio.
 *
 * `label` is the owner's own name for their copy of the asset ("Home", "Dad's
 * gold bar"), resolved server-side against the holding. Everything else falls
 * back to the shared catalog, so a row without a nickname reads exactly as it
 * always did. Rows arrive from three shapes — valuation items, ledger entries
 * and the asset catalog — hence the spread of key names.
 */
/**
 * Wrap a name in Unicode first-strong isolates before it goes into a sentence.
 *
 * A Persian ticker inside an English sentence ("Sell all of خگستر 2?") takes the
 * neighbouring digits and punctuation with it under the bidi algorithm, so the
 * sentence renders scrambled. FSI…PDI makes the name its own direction island.
 * Plain strings only -- confirm(), aria-label, title -- where `<bdi>` cannot go.
 */
export const isolate = (text) => `\u2068${text}\u2069`;

/**
 * The status word for a holding's price. The server calls a price "live" when
 * no newer one could exist -- which, with its market shut, is the last close.
 * "Live" beside "Stocks closed" read as false, so it says "Last close" then.
 * `markets` is the valuation's per-market clock list.
 */
export function isLastClose(item, markets = []) {
  if (item?.quality_status !== "live") return false;
  const group =
    item.symbol || item.class === "Stock" ? "stocks"
      : item.class === "Gold" || item.class === "Cash" ? "gold_fx"
        : item.class === "Crypto" ? "crypto" : null;
  const clock = (markets || []).find((m) => m.market === group);
  return Boolean(clock && clock.open === false);
}

export const priceStatus = (item, markets = []) =>
  isLastClose(item, markets) ? translate("Last close") : humanize(item?.quality_status);

export const holdingLabel = (row) =>
  row?.label || row?.name_fa || row?.asset_name_fa || row?.asset ||
  row?.name || row?.asset_name || row?.key || row?.asset_key || "—";

/**
 * A held quantity, printed to the precision the asset can actually be held in.
 *
 * `quantity_step` is the server's declaration of what one unit is (see
 * `Asset.quantity_step`): "1" for anything counted — a share, a coin, a bar, a
 * banknote — and a fractional step for the three units that genuinely divide.
 * Printing four decimals on all of them turned 1,200 shares into "1,200.0000"
 * and implied a fraction of a share was a thing you could own.
 */
export const isWholeUnit = (step) => String(step ?? "") === "1";

export const quantity = (n, step) => {
  if (isWholeUnit(step)) return num(n, 0);
  const s = String(step ?? "");
  const dot = s.indexOf(".");
  return num(n, dot < 0 ? 4 : Math.min(8, s.length - dot - 1));
};

/** Floor area, e.g. "91 m²". */
export const area = (sqm) => (bad(sqm) ? "—" : ltr(num(sqm, 2) + " m²"));

/** Real-estate unit price: what one square meter costs, e.g. "100,000,000 T / m²". */
export const perSqm = (n, basis) => (bad(n) ? "—"
  : `${currentLang() === "fa" ? "\u2067" : "\u2066"}${money(n, basis)} / m²\u2069`);

/**
 * The current price of one unit of a valuation row, in the basis the row is in.
 *
 * A house's `unit_price` is not its price (its `quantity` is a per-m² figure),
 * so it reads its own field. Zero means "no price", never "worth nothing": the
 * server values such a row at null, and a printed 0 would contradict it.
 */
export const holdingUnitPrice = (row, basis) => {
  const price = row.is_house ? row.price_per_sqm_tomans : row.unit_price;
  if (!(Number(price) > 0)) return "—";
  return row.is_house ? perSqm(price, basis) : unitPrice(price, row.unit_price_currency, basis);
};

/**
 * A colour per asset class, wherever it appears. Assigned by rank, Gold was
 * blue on one screen and orange on the next the moment cash outgrew it.
 */
export const CLASS_COLOR = {
  Gold: "var(--c-asset-gold)",
  Cash: "var(--c-asset-cash)",
  Stock: "var(--c-asset-stock)",
  Crypto: "var(--c-asset-crypto)",
  "Real Estate": "var(--c-asset-house)",
  Other: "var(--c-axis)",
};

/**
 * Holdings grouped by asset class, for the allocation rings.
 *
 * Account cash joins the "Cash" class (USD, EUR and USDT are already there):
 * it is part of the total above the ring, and a second "Cash" slice beside
 * the first read as two different things. Empty classes are dropped -- an
 * unpriced holding is not a 0% slice. Beyond eight, the tail becomes "Other".
 */
export function allocationByClass(items, cash = 0) {
  const totals = new Map();
  for (const it of items || []) {
    const key = it.class || "Other";
    totals.set(key, (totals.get(key) || 0) + Number(it.value || 0));
  }
  if (Number(cash) > 0) totals.set("Cash", (totals.get("Cash") || 0) + Number(cash));
  const groups = [...totals.entries()]
    .filter(([, value]) => value > 0)
    .map(([key, value]) => ({ key, name: humanize(key), value, color: CLASS_COLOR[key] || CLASS_COLOR.Other }))
    .sort((a, b) => b.value - a.value);
  if (groups.length <= 8) return groups;
  const rest = groups.slice(7).reduce((sum, g) => sum + g.value, 0);
  return [...groups.slice(0, 7), { key: "Other", name: humanize("Other"), value: rest, color: CLASS_COLOR.Other }];
}

/** `money` that always shows its sign. */
export const signedMoney = (v, basis) => signed((n) => money(n, basis))(v);

/** A signed whole amount with no currency mark, where the label names it. */
export const signedNumber = signed((v) => num(v, 0));

/** A day's change of a whole portfolio is often under 0.1%, so it keeps two decimals. */
export const signedPct2 = signed((v) => pct(v, 2));

/** Percentage points between two growth fractions: 0.52 against 0.46 is "+6". */
export const points = signed((v) => num(Number(v) * 100, 1));
