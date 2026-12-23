import { useSyncExternalStore } from "react";
import { useT } from "../../i18n.js";
import { holdingLabel, isolate } from "../../format.js";

/** The four spans the comparison, the map and the effects list share. */
export const PERIODS = [
  { value: "day", label: "Today" },
  { value: "30", label: "1 month" },
  { value: "90", label: "3 months" },
  { value: "365", label: "1 year" },
];

// Why a change is empty, as the server says it (services/changes.py).
export const NO_CHANGE = {
  typed_price: "You typed this price yourself, so it has no daily change.",
  missing_price: "There is no price for it right now.",
  no_history: "There is no price from that far back.",
  price_gap_exceeded: "It went more than five market days without a price.",
  not_traded: "It has not traded since the last close.",
};

const phone = () => window.matchMedia?.("(max-width: 639px)");
const subscribe = (fn) => {
  const query = phone();
  query?.addEventListener("change", fn);
  return () => query?.removeEventListener("change", fn);
};

export const usePhone = () => useSyncExternalStore(subscribe, () => Boolean(phone()?.matches), () => false);

/** A list of names in one sentence, each its own direction. */
export const nameList = (names, t) => names.map(isolate).join(t(", "));

/**
 * The valuation's rows with their changes beside them, largest first and
 * switched-off ones last. One list for the map, the effects and the table.
 */
export function holdingRows(worth, changes, activeId) {
  const id = (account, key) => `${account ?? activeId}:${key}`;
  const moved = new Map((changes?.holdings || []).map((h) => [id(h.account_id, h.key), h]));
  return [...(worth?.items || []), ...(worth?.hidden_items || [])]
    .map((item) => {
      const asset = item.is_hidden ? null : changes?.assets?.[item.key];
      return {
        id: id(item.account_id, item.key),
        item,
        name: holdingLabel(item),
        value: Number(item.value) || 0,
        changes: asset?.changes || {},
        trend: asset?.trend || [],
        session: asset?.session || null,
        effects: moved.get(id(item.account_id, item.key))?.effects || {},
        beside: moved.get(id(item.account_id, item.key))?.beside || {},
        company: item.is_hidden ? undefined : changes?.companies?.[item.key],
      };
    })
    .sort((a, b) =>
      Boolean(a.item.is_hidden) - Boolean(b.item.is_hidden) || b.value - a.value || a.name.localeCompare(b.name));
}

/** The mark that ties a name to its colour. The name is always beside it. */
export const Swatch = ({ color }) => (
  <span aria-hidden="true" className="inline-block size-2.5 shrink-0 rounded-[3px]" style={{ background: color }} />
);

/** Prices are compared in Toman whatever the page is priced in; say so when it matters. */
export function TomanNote({ basis }) {
  const t = useT();
  if (!basis || basis === "nominal_toman") return null;
  return <p className="mt-3 text-[13px] text-muted">{t("Changes are measured in Toman, whatever currency the page shows.")}</p>;
}
