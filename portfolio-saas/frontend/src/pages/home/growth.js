/**
 * The comparison's lines as growth since the start of the period.
 *
 * The server's window opens a few days early (it keeps spare days so a holiday
 * cannot leave a line without a first price), so "1 month" arrived as 36 days
 * and gold grew by one figure here and another in the holdings table. The
 * holdings measure from the last day at or before N days ago; so does this.
 * Without such a day the whole answer is used, and `short` says so.
 */
export function growthSince(series, days, today = new Date()) {
  if (!series?.length) return { lines: [], start: null, short: false };
  let from = 0;
  let short = false;
  if (days) {
    const target = new Date(today.getTime() - days * 86400000).toISOString().slice(0, 10);
    from = series.findLastIndex((row) => row.x.slice(0, 10) <= target);
    if (from < 0) {
      from = 0;
      short = (Date.parse(series[0].x) - Date.parse(target)) / 86400000 > 7;
    }
  }
  const base = series[from];
  const lines = series.slice(from).map((row) => {
    const out = { x: row.x };
    for (const key of Object.keys(row)) {
      if (key === "x") continue;
      out[key] = row[key] == null || !(Number(base[key]) > 0) ? null : Number(row[key]) / Number(base[key]) - 1;
    }
    return out;
  });
  return { lines, start: base.x, short };
}

/**
 * "Did it beat gold and the dollar?", from growth fractions by line key.
 * `split` is one of each; `won` / `lost` is an answer for one of the two only.
 * Level is not a win. Null when there is nothing to compare with.
 */
export function verdict(growth) {
  const you = growth.portfolio;
  const known = ["gold_18k_gram", "usd_cash"].filter((key) => growth[key] != null);
  if (you == null || !known.length) return null;
  const won = known.filter((key) => (you - growth[key]) * 100 >= 0.05);
  const lost = known.filter((key) => !won.includes(key));
  if (known.length === 2) return { kind: !lost.length ? "both" : !won.length ? "neither" : "split", won: won[0], lost: lost[0] };
  const other = known[0] === "usd_cash" ? "gold_18k_gram" : "usd_cash";
  return { kind: won.length ? "won" : "lost", won: won[0], lost: lost[0], other };
}
