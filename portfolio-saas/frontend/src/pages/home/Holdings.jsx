import { useState } from "react";
import { Link } from "react-router-dom";
import { adminAssetEvidence, priceHistory } from "../../api.js";
import AddTransactionDialog from "../../components/AddTransactionDialog.jsx";
import { AreaTrend, MiniTrend } from "../../components/charts.jsx";
import { Async, Badge, Button, Card, Delta, Drawer, Empty, ButtonLink, Table } from "../../components/ui.jsx";
import {
  ago, area, date, holdingUnitPrice, humanize, isLastClose, money, pctShare, priceStatus, quantity,
  signedNumber, signedPct,
} from "../../format.js";
import { useT } from "../../i18n.js";
import { useApi } from "../../useApi.js";
import { NO_CHANGE, PERIODS, TomanNote } from "./shared.jsx";

const ITEM_BADGE = { live: "good", manual: "warn", stale: "warn", quota: "serious", fallback: "serious", unavailable: "critical" };

// The words in the holdings table, behind the card's (i).
const PRICING_TERMS = [
  ["Unit price", "the current price of one share, coin or gram, or of one square metre of a house. Stocks are quoted in Rial (﷼); 10 Rial is 1 Toman (T)."],
  ["Today", "from the last close of that market to the newest price. On a day the market is shut it is the last session's change."],
  ["Live", "priced within the last 5 minutes, or the last price from the latest session while that market is shut."],
  ["Manual", "house or real-estate values updated within the last 90 days."],
  ["Stale", "the quote is from a previous session; a fresher one should have arrived."],
  ["Daily limit", "our price source's daily limit is reached; showing the last known price, which is not current."],
  ["Mixed", "some prices are old, limited, or from our archive."],
];

function PricingGlossary() {
  const t = useT();
  return (
    <div data-testid="dashboard-pricing-glossary">
      <ul className="space-y-1">
        {PRICING_TERMS.map(([term, meaning]) => (
          <li key={term}><strong className="text-text">{t(term)}</strong> — {t(meaning)}</li>
        ))}
      </ul>
    </div>
  );
}

/** A change, or "—" with the reason on hover. The drawer writes the reason out. */
function Change({ row, period }) {
  const t = useT();
  const change = row.changes?.[period];
  if (change?.change == null) {
    const why = row.item?.is_house ? NO_CHANGE.typed_price : NO_CHANGE[change?.reason];
    return <span title={why ? t(why) : undefined}>—</span>;
  }
  return <Delta value={change.change} format={signedPct} />;
}

const amountOf = (item) => (item.is_house ? area(item.area_sqm) : quantity(item.quantity, item.quantity_step));

function StatusBadges({ item, markets }) {
  return (
    <>
      {item.is_hidden && <Badge variant="warn">Not counted</Badge>}
      <Badge variant={isLastClose(item, markets) ? "neutral" : ITEM_BADGE[item.quality_status] || "neutral"}>{priceStatus(item, markets)}</Badge>
      {item.price_unit_status === "unverified" && <Badge variant="warn">unverified unit</Badge>}
    </>
  );
}

/** Everything owned, before loans: what each holding's share is a share of. */
const ownedTotal = (rows, cash) =>
  rows.reduce((sum, r) => sum + (r.item.is_hidden ? 0 : r.value), 0) + Math.max(Number(cash) || 0, 0) || 1;

export default function HoldingsCard({ state, activeId, portfolio, onChanged, onOpen }) {
  const t = useT();
  const [adding, setAdding] = useState(false);

  // Flat holding rows with their owning account attached — what the add dialog
  // needs to revalue a property it already holds.
  const allHoldings = portfolio.accounts.flatMap((a) =>
    (a.holdings || []).map((h) => ({ ...h, account_id: a.id }))
  );

  return (
    <Card
      title="Holdings"
      testId="dashboard-holdings"
      info={<PricingGlossary />}
      actions={(
        <div className="flex flex-wrap items-center gap-2">
          <ButtonLink to="/activity" data-testid="dashboard-holdings-manage-link">Edit in Activity</ButtonLink>
          <Button variant="primary" onClick={() => setAdding(true)} data-testid="dashboard-add-button">Add an asset</Button>
        </div>
      )}
    >
      <Async {...state} testId="dashboard-holdings-body" shape="table">
        {(data) => <HoldingsBody data={data} activeId={activeId} onOpen={onOpen} />}
      </Async>
      {adding && (
        <AddTransactionDialog
          accountId={activeId}
          accounts={portfolio.accounts}
          holdings={allHoldings}
          onClose={() => setAdding(false)}
          onSaved={onChanged}
        />
      )}
      <span className="sr-only">{t("Choose a row for its details.")}</span>
    </Card>
  );
}

function HoldingsBody({ data, activeId, onOpen }) {
  const t = useT();
  const { rows, basis, markets, worth } = data;
  const owned = ownedTotal(rows, worth.cash_tomans);
  const hidden = rows.filter((r) => r.item.is_hidden).length;
  const priceable = rows.filter((r) => !r.item.is_hidden && r.item.quality_status !== "manual" && !r.item.is_house);
  const stale = priceable.filter((r) => r.item.quality_status && r.item.quality_status !== "live").length;

  const loans = (worth.liabilities || []).map((l) => ({
    id: `loan:${l.account_id ?? ""}:${l.id}`,
    loan: true,
    name: l.label || t("Loan"),
    value: -Number(l.amount_tomans),
    item: { account_name: l.account_name },
  }));

  const columns = [
    {
      key: "asset",
      header: "Asset",
      mobile: "title",
      render: (r) => (r.loan ? (
        <span className="inline-flex flex-wrap items-center gap-1.5"><bdi className="font-medium">{r.name}</bdi> <Badge>Loan</Badge></span>
      ) : (
        <span className="inline-flex flex-wrap items-center gap-1.5">
          <button
            type="button"
            onClick={() => onOpen(r.id)}
            className="text-start font-medium underline-offset-2 hover:underline"
            title={[r.item.name_fa || r.item.asset, r.item.class ? humanize(r.item.class) : ""].filter(Boolean).join(" · ")}
            data-testid="dashboard-holding-open"
          >
            <bdi>{r.name}</bdi>
          </button>
          {/* Only what is out of the ordinary; the drawer always says. */}
          {(r.item.is_hidden || !["live", "manual"].includes(r.item.quality_status) || r.item.price_unit_status === "unverified") && (
            <StatusBadges item={r.item} markets={markets} />
          )}
        </span>
      )),
    },
    { key: "qty", header: "Size / quantity", align: "right", mobile: "meta", render: (r) => (r.loan ? "—" : amountOf(r.item)) },
    { key: "price", header: "Unit price", align: "right", mobile: "meta2", render: (r) => (r.loan ? "—" : holdingUnitPrice(r.item, basis)) },
    {
      key: "trend",
      header: "1-year trend",
      mobile: "hide",
      render: (r) => (r.trend?.some((v) => v != null) ? <span dir="ltr" className="inline-block align-middle text-muted"><MiniTrend points={r.trend} /></span> : "—"),
    },
    {
      key: "value",
      header: "Value",
      align: "right",
      mobile: "value",
      render: (r) => {
        const text = money(r.loan ? r.value : r.item.value, basis);
        return r.item.is_hidden ? <span className="line-through">{text}</span> : text;
      },
    },
    { key: "today", header: "Today", align: "right", mobile: "meta", render: (r) => (r.loan ? "—" : <Change row={r} period="day" />) },
    { key: "year", header: "1 year", align: "right", mobile: "meta2", render: (r) => (r.loan ? "—" : <Change row={r} period="365" />) },
    { key: "weight", header: "Share", align: "right", mobile: "hide", render: (r) => (r.loan || r.item.is_hidden || !r.value ? "—" : pctShare(r.value / owned)) },
  ];
  if (activeId == null) {
    columns.splice(1, 0, {
      key: "portfolio",
      header: "Portfolio",
      mobile: "hide",
      render: (r) => (
        <span dir="auto" className="inline-block max-w-[9rem] sm:max-w-[7rem] xl:max-w-[9rem] truncate align-bottom" title={r.item.account_name || ""}>
          {r.item.account_name || "—"}
        </span>
      ),
    });
  }

  return (
    <>
      {priceable.length > 0 && stale / priceable.length >= 0.5 && (
        <div
          role="status"
          data-testid="dashboard-stale-banner"
          className="mb-3 rounded-lg border border-[var(--c-warn)]/40 bg-[var(--c-warn)]/10 px-4 py-3 text-sm"
        >
          {t("{n} of {total} prices aren't live — showing the last known price.", { n: stale, total: priceable.length })}
        </div>
      )}
      {hidden > 0 && (
        <p className="mb-3 text-sm text-muted" data-testid="dashboard-holdings-hidden-note">
          {t(hidden === 1 ? "1 asset switched off and left out of every figure." : "{n} assets switched off and left out of every figure.", { n: hidden })}
        </p>
      )}
      <Table
        testId="dashboard-holdings-table"
        caption="Portfolio holdings"
        mobileCards
        rowKey={(r) => r.id}
        rows={[...rows, ...loans]}
        columns={columns}
        empty="No holdings priced yet."
        rowClass={(r) => (r.item.is_hidden ? "text-muted" : "")}
        onOpen={(r) => { if (!r.loan) onOpen(r.id); }}
      />
      <TomanNote basis={basis} />
    </>
  );
}

function Fact({ label, children }) {
  const t = useT();
  return (
    <div className="flex items-baseline justify-between gap-4 border-t border-border py-2 text-sm first:border-t-0">
      <dt className="text-muted">{t(label)}</dt>
      <dd className="tabular text-end">{children}</dd>
    </div>
  );
}

/** One holding: its price over a year, what it is worth, and how it moved. */
export function HoldingDrawer({ row, data, admin, onClose }) {
  const t = useT();
  const { item } = row;
  const owned = ownedTotal(data.rows, data.worth.cash_tomans);
  const reasons = [...new Set(PERIODS.map((p) => row.changes[p.value]?.reason).filter(Boolean))];
  return (
    <Drawer title={row.name} subtitle={item.class ? humanize(item.class) : undefined} onClose={onClose} testId="home-holding">
      {!item.is_house && <PriceYear assetKey={item.key} />}
      <dl>
        {item.account_name && <Fact label="Portfolio"><bdi>{item.account_name}</bdi></Fact>}
        <Fact label="Size / quantity">{amountOf(item)}</Fact>
        <Fact label="Unit price">{holdingUnitPrice(item, data.basis)}</Fact>
        <Fact label="Value">{money(item.value, data.basis)}</Fact>
        {!item.is_hidden && row.value > 0 && <Fact label="Share">{pctShare(row.value / owned)}</Fact>}
        <Fact label="Status"><span className="inline-flex flex-wrap justify-end gap-1"><StatusBadges item={item} markets={data.markets} /></span></Fact>
        {item.priced_at && <Fact label="Priced">{ago(item.age_seconds)}</Fact>}
      </dl>
      <h3 className="mt-5 mb-1 text-sm font-bold">{t("Change, in Toman")}</h3>
      <dl>
        {PERIODS.map((p) => (
          <Fact key={p.value} label={p.label}>
            <span className="inline-flex flex-wrap justify-end gap-x-3">
              {row.effects[p.value] != null && <Delta value={row.effects[p.value]} format={signedNumber} />}
              <Change row={row} period={p.value} />
            </span>
          </Fact>
        ))}
      </dl>
      {(item.is_house ? ["typed_price"] : reasons).map((r) => (
        <p key={r} className="mt-2 text-[13px] text-muted">{t(NO_CHANGE[r] || humanize(r))}</p>
      ))}
      <p className="mt-5 text-sm">
        <Link to="/activity" className="text-[var(--c-accent-text)] underline underline-offset-2">{t("Edit in Activity")}</Link>
      </p>
      {admin && <Evidence assetKey={item.key} />}
    </Drawer>
  );
}

function PriceYear({ assetKey }) {
  const t = useT();
  const state = useApi(() => priceHistory(assetKey, 365), [assetKey]);
  return (
    <div className="mb-4">
      <Async {...state} testId="home-holding-price" minHeight={210} shape="chart">
        {(data) => {
          const points = (data.points || []).map((p) => ({ x: p.date, y: p.price }));
          if (points.length < 2) return <Empty minHeight={120}>No daily prices for this one yet.</Empty>;
          return (
            <>
              <AreaTrend data={points} height={190} longTicks={points.length > 180} label="Price over the last year" currency={data.asset?.unit === "Rial" ? "rial" : "toman"} />
              <p className="mt-1 text-[13px] text-muted">
                {t(data.asset?.unit === "Rial" ? "Daily close of one unit, in Rial. The last one is from {date}." : "Daily close of one unit, in Toman. The last one is from {date}.", { date: date(data.latest_date) })}
              </p>
            </>
          );
        }}
      </Async>
    </div>
  );
}

/** Operators only: what each claim about this price rests on. */
function Evidence({ assetKey }) {
  const t = useT();
  const state = useApi(() => adminAssetEvidence(assetKey), [assetKey]);
  return (
    <section className="mt-6 border-t border-border pt-4" data-testid="dashboard-why-drawer">
      <h3 className="mb-2 text-sm font-bold">{t("Why this price")}</h3>
      <Async {...state} testId="dashboard-why-body">
        {(data) => (
          <div className="space-y-2 text-sm">
            {(data.claims || []).map((c) => (
              <p key={c.id} title={c.definition}>
                <Badge variant={c.passed ? "good" : "warn"}>{c.label}: {c.passed ? "yes" : "no"}</Badge>
              </p>
            ))}
            <p className="text-muted">
              Source {data.displayed_value?.source || "—"} · as of {data.displayed_value?.priced_at || data.displayed_value?.archive_record?.date || "—"}
            </p>
            {data.suggested_cli && <p className="text-xs text-muted">{data.suggested_cli}</p>}
          </div>
        )}
      </Async>
    </section>
  );
}
