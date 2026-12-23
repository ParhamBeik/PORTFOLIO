import { useMemo, useState } from "react";
import { GrowthScale, HoldingsMap } from "../../components/charts.jsx";
import { Async, Card, Delta, Empty, Tabs, toneClass, toneFor } from "../../components/ui.jsx";
import { CLASS_COLOR, date, humanize, isolate, moneyCompact, signedNumber, signedPct2 } from "../../format.js";
import { localDigits, useT } from "../../i18n.js";
import { nameList, PERIODS, TomanNote, usePhone } from "./shared.jsx";
import { adjustedNote, besideNote, sessionNotes, verdict } from "./why.js";

// The change that earns the full colour, per period.
const LIMIT = { day: 0.03, 30: 0.07, 90: 0.25, 365: 0.6 };
const CLASS_ORDER = Object.keys(CLASS_COLOR);
const SHOWN_EFFECTS = 6;

/** Tiles grouped by asset type, for `HoldingsMap`. */
function mapGroups(rows, period, basis) {
  const groups = new Map();
  for (const row of rows) {
    const key = CLASS_ORDER.includes(row.item.class) ? row.item.class : "Other";
    if (!groups.has(key)) groups.set(key, { key, name: humanize(key), items: [] });
    groups.get(key).items.push({
      key: row.id,
      name: row.name,
      value: row.value,
      valueText: moneyCompact(row.value, basis),
      change: row.changes[period]?.change ?? null,
      trend: row.trend,
    });
  }
  return [...groups.values()];
}

/**
 * The map and "What changed the total?" beside it: two cards, one period.
 * `state` carries `{ rows, basis, totals }`.
 */
export default function MapSection({ state, onOpen }) {
  const t = useT();
  const phone = usePhone();
  const [period, setPeriod] = useState("day");
  const [house, setHouse] = useState(false);
  return (
    <div className="grid grid-cols-1 gap-3 sm:gap-[18px] lg:grid-cols-[1.9fr_1fr] lg:items-start">
      <Card
        title="Map of your holdings"
        subtitle="Size is value, colour is change"
        className="min-w-0"
        testId="home-map"
        actions={(
          <div className="flex flex-wrap items-center gap-x-4 gap-y-2">
            {state.data?.rows.some((r) => r.item.is_house) && (
              <label className="inline-flex min-h-9 cursor-pointer items-center gap-2 text-[13px]">
                <input
                  type="checkbox"
                  className="size-4 accent-[var(--c-key)]"
                  checked={house}
                  onChange={(e) => setHouse(e.target.checked)}
                  data-testid="home-map-house"
                />
                {t("Show property")}
              </label>
            )}
            <Tabs options={PERIODS} value={period} onChange={setPeriod} label="Period" testId="home-map-period" />
          </div>
        )}
      >
        <Async {...state} testId="home-map-body" minHeight={phone ? 500 : 440} shape="chart">
          {(data) => (
            <MapBody data={data} period={period} house={house} height={phone ? 470 : 410} onOpen={onOpen} />
          )}
        </Async>
      </Card>
      <Card
        title="What changed the total?"
        subtitle={{ day: "Today, since each market's last close", 30: "Over the last month", 90: "Over the last 3 months", 365: "Over the last year" }[period]}
        className="min-w-0"
        testId="home-effects"
        info={<p>{t("How much prices moved what you hold now. Buying more does not count as a gain, and money you moved in or out is not here.")} {t("On the day a share pays a dividend or issues new shares its price opens lower, and it can look like a fall here until the exchange's daily record arrives that evening.")}</p>}
      >
        <Async {...state} testId="home-effects-body" minHeight={phone ? 300 : 440} shape="table">
          {(data) => <Effects data={data} period={period} />}
        </Async>
      </Card>
    </div>
  );
}

function MapBody({ data, period, house, height, onOpen }) {
  const t = useT();
  const { rows, basis } = data;
  const groups = useMemo(
    () => mapGroups(rows.filter((r) => !r.item.is_hidden && r.value > 0 && (house || !r.item.is_house)), period, basis),
    [rows, period, basis, house],
  );
  if (!groups.length) {
    return (
      <Empty testId="home-map-empty" minHeight={200}>
        {rows.some((r) => r.item.is_house) ? "You hold only property. Switch it on above to see it here." : "No priced holdings yet."}
      </Empty>
    );
  }
  return (
    <>
      <HoldingsMap groups={groups} limit={LIMIT[period]} height={height} onSelect={(d) => onOpen(d.key)} testId="home-map-tiles" />
      <div className="mt-3 flex flex-wrap items-center justify-between gap-x-6 gap-y-2">
        <GrowthScale limit={LIMIT[period]} testId="home-map-scale" />
        <p className="text-[13px] text-muted">{t("Choose a tile for its details.")}</p>
      </div>
    </>
  );
}

/** A bar from the middle: left for a fall, right for a rise, in both languages. */
function EffectBar({ value, most }) {
  const width = most > 0 ? (Math.abs(value) / most) * 50 : 0;
  return (
    <span aria-hidden="true" dir="ltr" className="relative block h-2 w-full">
      <span className="absolute inset-y-0 left-1/2 w-px bg-border" />
      <span
        className="absolute inset-y-0 rounded-sm"
        style={{
          width: `${width}%`,
          left: value < 0 ? `${50 - width}%` : "50%",
          background: value < 0 ? "var(--c-critical-text)" : "var(--c-good-text)",
        }}
      />
    </span>
  );
}

const Note = ({ children, testId }) => (
  children ? <p className="mt-1.5 text-[13px] leading-6 text-muted" data-testid={testId}>{children}</p> : null
);

/** One filing: its title as the link, and when it was filed. Never why. */
function Filing({ filing, sameDay }) {
  const t = useT();
  const time = filing.time && localDigits(filing.time);
  const when = [date(filing.date), time].filter(Boolean).join(t(", "));
  const title = <bdi className="line-clamp-2">{filing.title}</bdi>;
  return (
    <li data-testid="home-effects-filing">
      {filing.link
        ? <a href={filing.link} target="_blank" rel="noopener noreferrer" className="block text-[var(--c-accent-text)] underline underline-offset-4">{title}</a>
        : title}
      <span className="text-muted">
        {sameDay
          ? (time ? t("Filed on the same day, at {time}", { time: isolate(time) }) : t("Filed on the same day"))
          : t("Filed on {when}", { when: isolate(when) })}
      </span>
    </li>
  );
}

/** A share's filings of the last week: the newest one, the others a tap away. */
function Filings({ row, period }) {
  const t = useT();
  const [first, ...more] = row.company?.filings || [];
  if (!first) return null;
  const item = (f) => <Filing key={f.id} filing={f} sameDay={period === "day" && f.date === row.session} />;
  return (
    <div className="mt-2 border-s-2 border-border ps-3 text-[13px] leading-6">
      <ul>{item(first)}</ul>
      {more.length > 0 && (
        <details>
          <summary className="flex min-h-9 cursor-pointer items-center text-muted underline underline-offset-4">
            {t(more.length === 1 ? "1 more filing this week" : "{n} more filings this week", { n: more.length })}
          </summary>
          <ul className="space-y-2 pb-1">{more.map(item)}</ul>
        </details>
      )}
    </div>
  );
}

function Effects({ data, period }) {
  const t = useT();
  const total = data.totals?.[period];
  const live = data.rows.filter((r) => !r.item.is_hidden);
  const known = live
    .filter((r) => r.effects[period] != null)
    .sort((a, b) => Math.abs(b.effects[period]) - Math.abs(a.effects[period]));
  const unknown = live.filter((r) => r.effects[period] == null);
  const counted = known.length > 0 && total?.effect != null;
  const top = counted ? known.slice(0, SHOWN_EFFECTS) : [];
  const rest = known.length - top.length;
  const lines = top.map((r) => ({ key: r.id, row: r, name: <bdi>{r.name}</bdi>, value: r.effects[period] }));
  if (counted && rest > 0) {
    lines.push({
      key: "rest",
      name: t(rest === 1 ? "1 other" : "{n} others", { n: rest }),
      // Taken from the server's own sum, so the lines always add up to it.
      value: total.effect - lines.reduce((sum, l) => sum + l.value, 0),
    });
  }
  const most = Math.max(0, ...lines.map((l) => Math.abs(l.value)));
  const nameOf = (key) => live.find((r) => r.item.key === key)?.name || humanize(key);
  // A share below the first six, or one with no change to show: a halted share
  // is the one whose filing matters most. Once each, whoever holds it.
  const listed = new Set(top.map((r) => r.item.key));
  const others = live.filter((r) => {
    if (!r.company?.filings?.length || listed.has(r.item.key)) return false;
    listed.add(r.item.key);
    return true;
  });
  const shown = new Set();
  const firstOf = (row) => !shown.has(row.item.key) && shown.add(row.item.key);
  return (
    <div data-testid="home-effects-list">
      {counted ? (
        <p className="mb-3 text-[15px] font-bold leading-7" data-testid="home-effects-verdict">
          {verdict(total, known.some((r) => r.effects[period]), nameOf, t)}
        </p>
      ) : (
        <Empty testId="home-effects-empty" minHeight={others.length ? 96 : 200}>No holding has a change to show for this period.</Empty>
      )}
      {counted && period === "day" && sessionNotes(data, t).map((note) => (
        <p key={note} className="mb-3 text-[13px] leading-6 text-muted" data-testid="home-effects-session">{note}</p>
      ))}
      <ul className="text-sm">
        {lines.map((l) => (
          <li key={l.key} className="border-t border-border py-2">
            <div className="flex items-baseline justify-between gap-3">
              <span className="min-w-0 truncate">{l.name}</span>
              <span className="tabular shrink-0"><Delta value={l.value} format={signedNumber} /></span>
            </div>
            <div className="mt-1.5"><EffectBar value={l.value} most={most} /></div>
            {l.row && (
              <>
                <Note testId="home-effects-beside">{besideNote(l.row, period, t)}</Note>
                <Note testId="home-effects-adjusted">{adjustedNote(l.row, period, t)}</Note>
                {firstOf(l.row) && <Filings row={l.row} period={period} />}
              </>
            )}
          </li>
        ))}
      </ul>
      {counted && (
        <div className="flex items-baseline justify-between gap-3 border-t border-border pt-3 text-sm font-bold">
          <span>{t("Sum, in Toman")}</span>
          <span className={`tabular ${toneClass(toneFor(total.effect))}`}>
            <bdi dir="ltr" className="inline-flex flex-wrap justify-end gap-x-2">
              <span data-testid="home-effects-sum">{signedNumber(total.effect)}</span>
              {total.change != null && <span>({signedPct2(total.change)})</span>}
            </bdi>
          </span>
        </div>
      )}
      {counted && unknown.length > 0 && (
        <p className="mt-3 text-[13px] text-muted" data-testid="home-effects-missing">
          {t("No change known, so not counted here: {names}.", { names: nameList(unknown.map((r) => r.name), t) })}
        </p>
      )}
      {others.length > 0 && (
        <details className="mt-3 text-[13px]" data-testid="home-effects-other-filings">
          <summary className="flex min-h-9 cursor-pointer items-center text-muted underline underline-offset-4">
            {t("Filings of your other shares")}
          </summary>
          {others.map((r) => (
            <div key={r.id} className="pb-3">
              <bdi className="font-bold">{r.name}</bdi>
              <Filings row={r} period={period} />
            </div>
          ))}
        </details>
      )}
      {live.some((r) => r.company?.filings?.length) && (
        <p className="mt-3 text-[13px] text-muted">{t("A filing beside a move does not mean it caused it.")}</p>
      )}
      <TomanNote basis={data.basis} />
    </div>
  );
}
