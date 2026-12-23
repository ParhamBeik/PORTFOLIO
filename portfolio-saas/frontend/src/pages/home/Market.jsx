import { useMemo, useState } from "react";
import { benchmarks } from "../../api.js";
import { MultiLineTrend } from "../../components/charts.jsx";
import { Async, Card, Delta, Empty, Table, Tabs } from "../../components/ui.jsx";
import { inScope, tagged } from "../../components/Worth.jsx";
import { date, num, pct, points, serverText, signedPct, tomanCompact } from "../../format.js";
import { useT } from "../../i18n.js";
import { useApi } from "../../useApi.js";
import { growthSince, verdict } from "./growth.js";
import { nameList, NO_CHANGE, PERIODS, Swatch, usePhone } from "./shared.jsx";

export const YOU = "portfolio";
// Short names, because they also stand at the ends of the lines.
export const LINES = {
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

/** Which lines are drawn: gold, the dollar and the index until a box is ticked. */
export function useLines() {
  const [on, setOn] = useState(() => new Set(OPENING));
  const toggle = (key) => setOn((cur) => {
    const next = new Set(cur);
    if (next.has(key)) next.delete(key); else next.add(key);
    return next;
  });
  return [on, toggle];
}

/** The rows that are switched on, as the chart takes them. */
export const drawnLines = (rows, on, t) =>
  rows.filter((r) => (r.key === YOU || on.has(r.key)) && r.growth != null)
    .map((r) => ({ key: r.key, name: t(r.name), color: r.color, width: r.key === YOU ? 3.5 : 1.8 }));

// The two questions Compare can answer, each in its own words: what was really
// bought, and today's holdings carried back. One never borrows the other's "Yes".
const ANSWER = {
  bought: {
    both: "Yes, your purchases beat both gold and the dollar.",
    neither: "No, your purchases did not beat gold or the dollar.",
    split: "Your purchases beat {won}, but not {lost}.",
    won: "Your purchases beat {won}. There is no answer for {other}.",
    lost: "Your purchases did not beat {lost}. There is no answer for {other}.",
  },
  held: {
    both: "What you hold now beat both gold and the dollar.",
    neither: "What you hold now did not beat gold or the dollar.",
    split: "What you hold now beat {won}, but not {lost}.",
    won: "What you hold now beat {won}. There is no answer for {other}.",
    lost: "What you hold now did not beat {lost}. There is no answer for {other}.",
  },
};

export function Answer({ about, rows, children, testId }) {
  const t = useT();
  const said = verdict(Object.fromEntries(rows.map((r) => [r.key, r.growth])));
  const than = (key) => key && t(LINES[key].than);
  return (
    <div className="mb-5" data-testid={testId}>
      <p className="text-xl leading-snug font-bold">
        {said
          ? t(ANSWER[about][said.kind], { won: than(said.won), lost: than(said.lost), other: than(said.other) })
          : t("There are not enough prices to answer yet.")}
      </p>
      <div className="mt-1.5 max-w-prose space-y-1 text-sm text-muted">{children}</div>
    </div>
  );
}

/**
 * Today's holdings carried back, against the market. Home shows it as it is;
 * Compare passes `answer` to open with the verdict, and `switcher` to reach the
 * other question.
 */
export default function MarketCard({
  activeId, nameOf, title = "Your portfolio against the market", testId = "home-market", answer = false, switcher,
}) {
  const t = useT();
  const phone = usePhone();
  const [period, setPeriod] = useState("365");
  const [on, toggle] = useLines();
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
  const series = useMemo(() => drawnLines(rows, on, t), [rows, on, t]);

  // "All" and a shorter span are named by their first day, never as "1 year".
  const over = short || period === "all" ? t("Since {date}", { date: date(start) }) : t(OVER[period]);
  const longTicks = lines.length > 0 && period !== "day" && Date.parse(lines[lines.length - 1].x) - Date.parse(start) > 180 * 86400000;
  const you = rows.find((r) => r.key === YOU)?.growth ?? null;
  const against = rows.filter((r) => r.than && r.growth != null).sort((a) => (a.key === "gold_18k_gram" ? -1 : 1));
  const lead = you != null && against.length
    ? `${over}: ${against.map((r) => standing(you, r.growth, r.than, t)).join(t(", "))}.`
    : null;

  const periods = <Tabs options={SPANS} value={period} onChange={setPeriod} label="Period" testId={`${testId}-period`} />;

  return (
    <Card
      title={title}
      lead={nothing || answer ? null : lead}
      testId={testId}
      actions={switcher ? <div className="flex flex-wrap gap-2">{switcher}{periods}</div> : periods}
    >
      {nothing ? (
        <Empty testId={`${testId}-empty`} minHeight={200}>Nothing you hold has a market price yet, so there is nothing to compare.</Empty>
      ) : (
        <Async {...state} testId={`${testId}-body`} minHeight={(phone ? 590 : 400) + (answer ? 90 : 0)} shape="chart">
          {(data) => (
            <>
              {answer && (
                <Answer about="held" rows={rows} testId={`${testId}-answer`}>
                  <p>{lead}</p>
                  <p>{t("This is about what you hold today, carried back in time. It is not what your purchases really did.")}</p>
                </Answer>
              )}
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
                    testId={`${testId}-chart`}
                  />
                </div>
                <div className="min-w-0">
                  <GrowthTable rows={rows} you={you} on={on} toggle={toggle} testId={testId} />
                </div>
              </div>
              <Notes testId={testId} data={data} period={period} nameOf={nameOf} shortFrom={short ? start : null} />
            </>
          )}
        </Async>
      )}
    </Card>
  );
}

/** `rows` with a `value` get a "Worth today" column, where a phone has no room for it. */
export function GrowthTable({ rows, you, on, toggle, testId }) {
  const t = useT();
  const phone = usePhone();
  const most = Math.max(...rows.map((r) => Math.abs(r.growth || 0)), 1e-9);
  return (
    <Table
      testId={`${testId}-table`}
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
                data-testid={`${testId}-line-${r.key}`}
              />
              <Swatch color={r.color} />
              <span className="whitespace-nowrap">{t(r.name)}</span>
            </label>
          ),
        },
        ...(!phone && rows.some((r) => r.value != null) ? [{
          key: "value",
          header: "Worth today",
          align: "right",
          render: (r) => <bdi className="whitespace-nowrap">{tomanCompact(r.value, 2)}</bdi>,
        }] : []),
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

function Notes({ testId, data, period, nameOf, shortFrom }) {
  const t = useT();
  return (
    <div className="mt-4 space-y-1 text-[13px] text-muted">
      <p data-testid={`${testId}-basis`}>
        {t("Your line is what you hold today, carried back in time, without property, account cash or loans. Holdings without enough price history are left out. It is not the history of your total.")}
      </p>
      <p>
        {t(period === "day"
          ? "Today runs from each market's last close to its newest price."
          : "These lines stop at the last daily close. The holdings list runs to the newest price, so its figures can differ a little.")}
      </p>
      {period === "all" && (
        <p data-testid={`${testId}-all`}>
          {t("All runs from the day you started tracking here (30 days at least), so it can be shorter than 1 year.")}
        </p>
      )}
      {shortFrom && (
        <p className="text-[var(--c-warn-text)]" data-testid={`${testId}-short`}>
          {t("These lines share prices only since {date}, so this does not cover the whole period.", { date: date(shortFrom) })}
        </p>
      )}
      {data.missing?.length > 0 && (
        <p data-testid={`${testId}-missing`}>{t("Not in your line, because the price history is incomplete: {names}.", { names: nameList(data.missing.map(nameOf), t) })}</p>
      )}
      <NotShown rows={data.unavailable} />
    </div>
  );
}

/** Lines the server could not draw, each with its reason. */
export function NotShown({ rows }) {
  const t = useT();
  return (rows || []).map((u) => (
    <p key={u.key}>{t("{name} not shown: {reason}.", { name: t(LINES[u.key]?.name || u.label), reason: serverText(NO_CHANGE[u.reason] ? "there is no recent price" : u.reason) })}</p>
  ));
}
