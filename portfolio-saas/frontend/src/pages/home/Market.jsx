import { useMemo, useState } from "react";
import { benchmarks } from "../../api.js";
import { MultiLineTrend } from "../../components/charts.jsx";
import { Async, Card, Delta, Empty, Table, Tabs } from "../../components/ui.jsx";
import { inScope, tagged } from "../../components/Worth.jsx";
import { date, num, pct, points, serverText, signedPct } from "../../format.js";
import { useT } from "../../i18n.js";
import { useApi } from "../../useApi.js";
import { growthSince } from "./growth.js";
import { nameList, NO_CHANGE, PERIODS, Swatch, usePhone } from "./shared.jsx";

const YOU = "portfolio";
// Short names, because they also stand at the ends of the lines.
const LINES = {
  portfolio: { name: "You", color: "var(--c-asset-you)" },
  gold_18k_gram: { name: "18k gold", color: "var(--c-asset-gold)", than: "gold" },
  emami_coin: { name: "Emami coin", color: "var(--c-asset-coin)" },
  usd_cash: { name: "Dollar", color: "var(--c-asset-cash)", than: "the dollar" },
  euro_cash: { name: "Euro", color: "var(--c-asset-euro)" },
  tse_index: { name: "Stock index", color: "var(--c-asset-stock)" },
};
const OPENING = [YOU, "gold_18k_gram", "usd_cash", "tse_index"];
// The map and the effects have no "All": a change is measured for four spans only.
const SPANS = [...PERIODS, { value: "all", label: "All" }];
const WINDOW = { day: 1, 30: 30, 90: 90, 365: 365, all: "all" };
const OVER = { day: "Today", 30: "Over 1 month", 90: "Over 3 months", 365: "Over 1 year" };

const percentAxis = (v, interval) =>
  pct(v, Math.min(2, Math.max(0, Math.ceil(-Math.log10(interval * 100) - 1e-9))));

/** "6 points ahead of gold", from two growth fractions. */
function standing(you, other, than, t) {
  const gap = (you - other) * 100;
  const size = Math.abs(gap) < 0.05 ? 0 : Math.abs(gap);
  if (!size) return t("level with {name}", { name: t(than) });
  const n = num(size, size < 10 ? 1 : 0);
  return t(gap > 0 ? "{n} points ahead of {name}" : "{n} points behind {name}", { n, name: t(than) });
}

/** Growth of each line at the last day, when it has a price there. */
function growthRows(labels, lines) {
  const last = lines[lines.length - 1];
  return Object.keys(labels || {})
    .filter((key) => LINES[key])
    .map((key) => ({ key, ...LINES[key], growth: last[key] ?? null }))
    .sort((a, b) => (b.growth ?? -Infinity) - (a.growth ?? -Infinity));
}

export default function MarketCard({ activeId, nameOf }) {
  const t = useT();
  const phone = usePhone();
  const [period, setPeriod] = useState("365");
  const [on, setOn] = useState(() => new Set(OPENING));
  const scope = `${activeId}:${period}`;
  const state = inScope(
    useApi(() => tagged(benchmarks(activeId, { window: WINDOW[period] }), scope), [scope], { pollMs: period === "day" ? 60000 : 0 }),
    scope,
  );
  // The server answers 400 when nothing held has a market price: only a house,
  // or nothing yet. That is an empty card, not a failure.
  const nothing = state.error?.status === 400 || (state.data && !state.data.series?.length);

  const { lines, start, short } = useMemo(
    // "All" is as long as the server says it is: since tracking began.
    () => growthSince(state.data?.series, period === "day" ? 0 : period === "all" ? state.data?.requested_window_days : WINDOW[period]),
    [state.data, period],
  );
  const rows = useMemo(() => (lines.length ? growthRows(state.data.labels, lines) : []), [state.data, lines]);
  const series = useMemo(
    () => rows.filter((r) => on.has(r.key) && r.growth != null)
      .map((r) => ({ key: r.key, name: t(r.name), color: r.color, width: r.key === YOU ? 3.5 : 1.8 })),
    [rows, on, t],
  );

  // "All" and a shorter span are named by their first day, never as "1 year".
  const over = short || period === "all" ? t("Since {date}", { date: date(start) }) : t(OVER[period]);
  const longTicks = lines.length > 0 && period !== "day" && Date.parse(lines[lines.length - 1].x) - Date.parse(start) > 180 * 86400000;
  const you = rows.find((r) => r.key === YOU)?.growth ?? null;
  const against = rows.filter((r) => r.than && r.growth != null).sort((a) => (a.key === "gold_18k_gram" ? -1 : 1));
  const lead = you != null && against.length
    ? `${over}: ${against.map((r) => standing(you, r.growth, r.than, t)).join(t(", "))}.`
    : null;

  const toggle = (key) => setOn((cur) => {
    const next = new Set(cur);
    if (next.has(key)) next.delete(key); else next.add(key);
    return next;
  });

  return (
    <Card
      title="Your portfolio against the market"
      lead={nothing ? null : lead}
      testId="home-market"
      actions={<Tabs options={SPANS} value={period} onChange={setPeriod} label="Period" testId="home-market-period" />}
    >
      {nothing ? (
        <Empty testId="home-market-empty" minHeight={200}>Nothing you hold has a market price yet, so there is nothing to compare.</Empty>
      ) : (
        <Async {...state} testId="home-market-body" minHeight={phone ? 590 : 400} shape="chart">
          {(data) => (
            <>
              <div className="grid grid-cols-1 gap-x-7 gap-y-4 lg:grid-cols-[1.25fr_1fr]">
                <div className="min-w-0">
                  <MultiLineTrend
                    series={series}
                    data={lines}
                    height={phone ? 250 : 330}
                    longTicks={longTicks}
                    formatValue={signedPct}
                    formatAxis={percentAxis}
                    formatX={period === "day" ? (x) => t(x === "now" ? "Now" : "Last close") : undefined}
                    endLabels
                    zeroLine
                    label="Growth of your portfolio against gold, the dollar and the stock index"
                    testId="home-market-chart"
                  />
                </div>
                <div className="min-w-0">
                  <GrowthTable rows={rows} you={you} on={on} toggle={toggle} />
                </div>
              </div>
              <Notes data={data} period={period} nameOf={nameOf} shortFrom={short ? start : null} />
            </>
          )}
        </Async>
      )}
    </Card>
  );
}

function GrowthTable({ rows, you, on, toggle }) {
  const t = useT();
  const most = Math.max(...rows.map((r) => Math.abs(r.growth || 0)), 1e-9);
  return (
    <Table
      testId="home-market-table"
      caption="Growth of each line"
      rowKey={(r) => r.key}
      rows={rows}
      rowClass={(r) => (r.key === YOU ? "bg-panel-2 font-bold" : "")}
      columns={[
        {
          key: "name",
          header: "Asset",
          render: (r) => (
            <label className={`flex min-h-6 items-center gap-2 ${r.key === YOU ? "" : "cursor-pointer"}`}>
              {/* Your own line is what the card is about, so it cannot be hidden. */}
              <input
                type="checkbox"
                className="size-4 accent-[var(--c-key)]"
                checked={r.key === YOU || on.has(r.key)}
                disabled={r.key === YOU || r.growth == null}
                onChange={() => toggle(r.key)}
                aria-label={t("Show {name} on the chart", { name: t(r.name) })}
                data-testid={`home-market-line-${r.key}`}
              />
              <Swatch color={r.color} />
              <span className="whitespace-nowrap">{t(r.name)}</span>
            </label>
          ),
        },
        {
          key: "growth",
          header: "Growth",
          align: "right",
          render: (r) => (
            <span className="inline-flex items-center gap-2">
              <span aria-hidden="true" className="hidden h-1.5 w-16 overflow-hidden rounded-full bg-panel-2 sm:block">
                {r.growth > 0 && <span className="block h-full rounded-full" style={{ width: `${(r.growth / most) * 100}%`, background: r.color }} />}
              </span>
              <Delta value={r.growth} format={signedPct} />
            </span>
          ),
        },
        {
          key: "lead",
          header: "Your lead",
          align: "right",
          render: (r) => (r.key === YOU || r.growth == null || you == null ? "—" : <Delta value={you - r.growth} format={points} />),
        },
      ]}
    />
  );
}

function Notes({ data, period, nameOf, shortFrom }) {
  const t = useT();
  return (
    <div className="mt-4 space-y-1 text-[13px] text-muted">
      <p data-testid="home-market-basis">
        {t("Your line is what you hold today, carried back in time, without property, account cash or loans. Holdings without enough price history are left out. It is not the history of your total.")}
      </p>
      <p>
        {t(period === "day"
          ? "Today runs from each market's last close to its newest price."
          : "These lines stop at the last daily close. The holdings list runs to the newest price, so its figures can differ a little.")}
      </p>
      {period === "all" && (
        <p data-testid="home-market-all">
          {t("All runs from the day you started tracking here (30 days at least), so it can be shorter than 1 year.")}
        </p>
      )}
      {shortFrom && (
        <p className="text-[var(--c-warn-text)]" data-testid="home-market-short">
          {t("These lines share prices only since {date}, so this does not cover the whole period.", { date: date(shortFrom) })}
        </p>
      )}
      {data.missing?.length > 0 && (
        <p data-testid="home-market-missing">{t("Not in your line, because the price history is incomplete: {names}.", { names: nameList(data.missing.map(nameOf), t) })}</p>
      )}
      {(data.unavailable || []).map((u) => (
        <p key={u.key}>{t("{name} not shown: {reason}.", { name: t(LINES[u.key]?.name || u.label), reason: serverText(NO_CHANGE[u.reason] ? "there is no recent price" : u.reason) })}</p>
      ))}
    </div>
  );
}
