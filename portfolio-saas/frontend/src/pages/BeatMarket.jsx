import { useMemo, useState } from "react";
import { Link } from "react-router-dom";
import { purchaseComparison } from "../api.js";
import { MultiLineTrend } from "../components/charts.jsx";
import { Async, Card, Empty, Tabs } from "../components/ui.jsx";
import { inScope, tagged } from "../components/Worth.jsx";
import { date, pct, toman } from "../format.js";
import { useT } from "../i18n.js";
import { useApi } from "../useApi.js";
import MarketCard, { Answer, drawnLines, GrowthTable, LINES, NotShown, useLines, YOU } from "./home/Market.jsx";
import { nameList, usePhone } from "./home/shared.jsx";

const TITLE = "Did I beat gold and the dollar?";
const QUESTIONS = [
  { value: "bought", label: "What I bought" },
  { value: "held", label: "What I hold now" },
];

// Why a holding is not in the answer, as the server says it (services/comparison.py).
const LEFT_OUT = {
  no_purchase: "No purchase day and price on record: {names}.",
  part_without_cost: "Only the part you recorded as bought is counted: {names}.",
  property: "Property has no market price to compare with: {names}.",
  no_own_history: "Priced from another asset or by hand, so without a price history: {names}.",
  missing_price: "Without a price right now: {names}.",
  no_recent_history: "Without recent daily prices: {names}.",
  paid_in_dollars: "Bought in dollars, so the cost in Toman is not known: {names}.",
};

/**
 * Compare opens with this. Recorded purchases answer the question; without any,
 * it falls back to today's holdings carried back in time and says so.
 */
export default function BeatMarket({ activeId, nameOf }) {
  const [picked, setPicked] = useState(null);
  const state = inScope(
    useApi(() => tagged(purchaseComparison(activeId), activeId), [activeId], { timeoutMs: 60000 }),
    activeId,
  );
  const none = state.data && !state.data.series?.length;
  const question = picked || (none ? "held" : "bought");
  const switcher = <Tabs options={QUESTIONS} value={question} onChange={setPicked} label="Compare" testId="beat-question" />;
  if (question === "held") {
    return <MarketCard activeId={activeId} nameOf={nameOf} title={TITLE} testId="beat" answer switcher={switcher} />;
  }
  return (
    <Card title={TITLE} testId="beat" actions={switcher}>
      <Bought state={state} none={none} />
    </Card>
  );
}

function Bought({ state, none }) {
  const t = useT();
  const phone = usePhone();
  if (none) {
    return (
      <>
        <Empty
          testId="beat-empty"
          minHeight={200}
          action={
            <Link to="/activity?add=trade" className="inline-flex min-h-10 items-center rounded-lg bg-key px-4 text-sm font-medium text-on-key hover:opacity-90">
              {t("Add something you bought")}
            </Link>
          }
        >
          No purchase here has a day and a price that can be replayed.
        </Empty>
        <LeftOut rows={state.data.left_out} />
      </>
    );
  }
  return (
    <Async {...state} testId="beat-body" minHeight={phone ? 680 : 490} shape="chart">
      {(data) => <Lines data={data} />}
    </Async>
  );
}

function Lines({ data }) {
  const t = useT();
  const phone = usePhone();
  const [on, toggle] = useLines();
  const rows = useMemo(
    () => data.lines.filter((line) => LINES[line.key])
      // Not "Your portfolio": what has no purchase on record is not in this line.
      .map((line) => ({ ...line, ...LINES[line.key], ...(line.key === YOU && { name: "Your purchases" }) }))
      .sort((a, b) => b.growth - a.growth),
    [data],
  );
  const series = useMemo(() => [
    ...drawnLines(rows, on, t),
    { key: "put_in", name: t("Money put in"), color: "var(--c-muted)", width: 1.2 },
  ], [rows, on, t]);
  const you = rows.find((r) => r.key === YOU);
  const elsewhere = rows.filter((r) => r.than).sort((a) => (a.key === "gold_18k_gram" ? -1 : 1));
  // A holding whose daily prices start after it was bought: a shorter line, and said so.
  const yours = data.series.find((row) => row[YOU] != null);
  const late = yours && yours !== data.series[0] ? yours.x : null;
  const share = data.held_value > 0 ? data.counted_value / data.held_value : null;

  return (
    <>
      <Answer about="bought" rows={rows} testId="beat-answer">
        <p>
          {t("You put in {paid} since {date}. It is worth {worth} today.", { paid: toman(data.put_in), date: date(data.since), worth: toman(you.value) })}
          {elsewhere.length > 0 && <> {t("The same money on the same days: {list}.", {
            list: elsewhere.map((r) => t("{value} in {name}", { value: toman(r.value), name: t(r.than) })).join(t(", ")),
          })}</>}
        </p>
        {share != null && (
          <p data-testid="beat-share">
            {t("This counts the purchases you recorded and still hold: {share} of the value of your holdings.", { share: pct(share, 0) })}
          </p>
        )}
      </Answer>
      <div className="grid grid-cols-1 gap-x-7 gap-y-4 lg:grid-cols-[1.25fr_1fr]">
        <div className="min-w-0">
          <MultiLineTrend
            series={series}
            data={data.series}
            height={phone ? 250 : 330}
            longTicks={Date.parse(data.series[data.series.length - 1].x) - Date.parse(data.since) > 180 * 86400000}
            endLabels
            axisWidth={84}
            label="Your purchases against the same money in gold, the dollar and the stock index"
            testId="beat-chart"
          />
        </div>
        <div className="min-w-0">
          <GrowthTable rows={rows} you={you.growth} on={on} toggle={toggle} testId="beat" />
        </div>
      </div>
      <div className="mt-4 space-y-1 text-[13px] text-muted">
        <p>{t("Each line is the same Toman, on the days you really bought. A step up is new money, not a gain. What you sold is out of every line, and cash dividends are not counted.")}</p>
        {late && <p className="text-[var(--c-warn-text)]" data-testid="beat-late">{t("Your line starts on {date}, because daily prices of something you bought start there. The table covers the whole time.", { date: date(late) })}</p>}
        {data.starts_low && <p data-testid="beat-starts-low">{t("The start of your line can sit below what you paid, because past share prices are already lowered for later dividends and new shares. The end of the line and the table are not affected.")}</p>}
        {data.index_date && <p>{t("The stock index runs to its last close, {date}.", { date: date(data.index_date) })}</p>}
        <NotShown rows={data.unavailable} />
      </div>
      <LeftOut rows={data.left_out} />
    </>
  );
}

function LeftOut({ rows }) {
  const t = useT();
  if (!rows?.length) return null;
  return (
    <div className="mt-4 rounded-lg bg-panel-2 px-3 py-2.5 text-[13px]" data-testid="beat-left-out">
      <p className="font-medium">{t("Not in this answer")}</p>
      <ul className="mt-1 space-y-0.5 text-muted">
        {Object.keys(LEFT_OUT).map((reason) => {
          const names = rows.filter((r) => r.reason === reason).map((r) => r.label);
          return names.length > 0 && <li key={reason}>{t(LEFT_OUT[reason], { names: nameList(names, t) })}</li>;
        })}
      </ul>
    </div>
  );
}
