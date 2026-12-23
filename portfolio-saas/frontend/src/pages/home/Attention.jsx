import { useState } from "react";
import CorporateActions, { useCorporateActions } from "../../components/CorporateActions.jsx";
import { Async, Button, Card, ButtonLink, Modal } from "../../components/ui.jsx";
import { useWorth } from "../../components/Worth.jsx";
import { ago, holdingLabel, isolate } from "../../format.js";
import { useT } from "../../i18n.js";

// The rest are under each share in "What changed the total?".
const SHOWN_FILINGS = 3;

function Icon({ kind }) {
  const paths = {
    shares: "M10 4v12M4 10h12",
    house: "M3.5 9.5 10 4l6.5 5.5M5.5 8.5V16h9V8.5",
    price: "M10 5.5v5.5M10 14.2v.1",
    filing: "M5.5 3.5h6l3 3v10h-9zM8 10h4M8 13h4",
  };
  return (
    <span aria-hidden="true" className="flex size-9 shrink-0 items-center justify-center rounded-lg bg-panel-2 text-muted">
      <svg width="20" height="20" viewBox="0 0 20 20" fill="none">
        <path d={paths[kind]} stroke="currentColor" strokeWidth="1.7" strokeLinecap="round" strokeLinejoin="round" />
      </svg>
    </span>
  );
}

function Item({ kind, title, detail, action }) {
  return (
    <li className="flex flex-wrap items-center gap-3 border-t border-border py-3 first:border-t-0 first:pt-0 last:pb-0 sm:flex-nowrap" data-testid={`home-attention-${kind}`}>
      <Icon kind={kind} />
      <div className="min-w-0 flex-1">
        <p className="text-sm font-bold">{title}</p>
        <p className="mt-0.5 text-[13px] text-muted">{detail}</p>
      </div>
      <div className="shrink-0">{action}</div>
    </li>
  );
}

/**
 * What only the reader can do, most urgent first. Each one the server can prove:
 * shares to confirm, a holding with no price, a property price older than 90
 * days, and a company's filing since yesterday that no alert of theirs covers.
 */
export default function AttentionCard({ valuationState, onBooked }) {
  const t = useT();
  const actions = useCorporateActions();
  const { changes } = useWorth();
  const [confirming, setConfirming] = useState(false);
  const pending = actions.data?.results || [];
  // One card for two answers: "nothing needs you" is only true when both said so.
  const state = {
    ...valuationState,
    error: valuationState.error || actions.error,
    loading: valuationState.loading || actions.loading,
    // Without the changes the rest of the list still stands; it only waits.
    data: valuationState.data && actions.data && (changes.data || changes.error) ? valuationState.data : null,
    reload: () => { valuationState.reload(); actions.reload(); },
  };
  return (
    <Card title="Needs your attention" testId="home-attention" className="min-w-0">
      <Async {...state} testId="home-attention-body" minHeight={120}>
        {(data) => {
          const items = [];
          if (pending.length) {
            items.push(
              <Item
                key="shares"
                kind="shares"
                title={t(pending.length === 1 ? "New shares of {symbol} to confirm" : "New shares to confirm: {n} capital increases", { symbol: isolate(pending[0].symbol), n: pending.length })}
                detail={t("We saw this in the exchange's prices. Check the number with your broker.")}
                action={<Button onClick={() => setConfirming(true)} data-testid="home-attention-shares-open">Check shares</Button>}
              />,
            );
          }
          const rowOf = (e) => (data.items || []).find((i) => i.key === e.asset_key && (e.account_id == null || i.account_id == null || i.account_id === e.account_id));
          for (const e of data.excluded || []) {
            const row = rowOf(e);
            items.push(
              <Item
                key={`price:${e.account_id}:${e.asset_key}`}
                kind="price"
                title={t("{name} has no price", { name: isolate(row?.label || row?.name_fa || row?.asset || e.asset_key) })}
                detail={t("It is left out of your total until a price arrives.")}
                action={<ButtonLink to="/?view=health">See why</ButtonLink>}
              />,
            );
          }
          for (const h of (data.items || []).filter((i) => i.is_house && i.quality_status === "stale")) {
            items.push(
              <Item
                key={`house:${h.account_id}:${h.key}`}
                kind="house"
                title={t("The price of {name} is old", { name: isolate(h.label || h.asset) })}
                detail={t("You last set it {age}. It counts in your total at that price.", { age: ago(h.age_seconds) })}
                action={<ButtonLink to="/activity?add=trade">Update price</ButtonLink>}
              />,
            );
          }
          const filed = Object.entries(changes.data?.companies || {})
            .filter(([, c]) => !c.alerted && c.filings[0]?.new && c.filings[0].link);
          for (const [key, { filings: [newest] }] of filed.slice(0, SHOWN_FILINGS)) {
            items.push(
              <Item
                key={`filing:${key}`}
                kind="filing"
                title={t("New filing from {name}", { name: isolate(holdingLabel((data.items || []).find((i) => i.key === key) || { key })) })}
                detail={<bdi className="line-clamp-2">{newest.title}</bdi>}
                action={<ButtonLink to={newest.link} target="_blank" rel="noopener noreferrer">Read it</ButtonLink>}
              />,
            );
          }
          if (!items.length) {
            return <p className="py-6 text-center text-sm text-muted" data-testid="home-attention-none">{t("Nothing needs you today.")}</p>;
          }
          return <ul>{items}</ul>;
        }}
      </Async>
      {confirming && pending.length > 0 && (
        <Modal title="Capital increases to confirm" onClose={() => setConfirming(false)} size="wide" testId="dashboard-corporate-actions">
          <CorporateActions rows={pending} onDecided={(booked) => { actions.reload(); if (booked) onBooked(); }} />
        </Modal>
      )}
    </Card>
  );
}
