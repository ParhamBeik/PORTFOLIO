// The words of "What changed the total?". Every figure comes from
// `GET /api/valuation/changes/`; nothing here is worked out from other data.
import { date, isolate, pct, pctShare, signedNumber, signedPct2, tomanCompact } from "../../format.js";

const GROUP = { Gold: "your gold", Stock: "your shares", Cash: "your currency", Crypto: "your crypto" };
const BESIDE = { gold_18k_gram: "18k gold", usd_cash: "US Dollar" };

/** "0.4%", with a second decimal only where the first would read as zero. */
const size = (change) => {
  const c = Math.abs(change);
  return isolate(c >= 0.0005 ? pct(c) : pctShare(c, 2));
};

/** "your gold fell 0.4%". A group of one is called by the holding's own name. */
function cause({ keys, change, effect, ...group }, nameOf, t) {
  const name = keys.length === 1 ? isolate(nameOf(keys[0])) : t(GROUP[group.class] || "the rest");
  return t(effect > 0 ? "{name} rose {pct}" : "{name} fell {pct}", { name, pct: size(change) });
}

/**
 * The sentence the card opens with. One type of asset is "mostly" the cause when
 * it made two thirds of the push in the total's own direction; otherwise the two
 * largest are named. `null` when there is no sum to talk about.
 */
export function verdict(total, moved, nameOf, t) {
  if (total?.effect == null) return null;
  if (!total.effect) return t(moved ? "Rises and falls cancelled each other out." : "Nothing you hold moved.");
  const up = total.effect > 0;
  const causes = (total.causes || []).filter((c) => c.effect && c.change != null);
  const push = causes.filter((c) => c.effect > 0 === up);
  const drag = causes.find((c) => c.effect > 0 !== up);
  const amount = tomanCompact(Math.abs(total.effect));
  if (!push.length) return t(up ? "Up {amount} Toman." : "Down {amount} Toman.", { amount });
  const pushed = push.reduce((sum, c) => sum + c.effect, 0);
  const named = push[0].effect / pushed >= 2 / 3 ? push.slice(0, 1) : push.slice(0, 2);
  const parts = named.map((c) => cause(c, nameOf, t));
  const causesText = parts.length === 2 ? t("{a} and {b}", { a: parts[0], b: parts[1] }) : parts[0];
  const all = named.length === push.length;
  const first = t(
    up
      ? (all ? "Up {amount} Toman, because {causes}." : "Up {amount} Toman, mostly because {causes}.")
      : (all ? "Down {amount} Toman, because {causes}." : "Down {amount} Toman, mostly because {causes}."),
    { amount, causes: causesText },
  );
  // Worth a word only when it took back a real part of the move.
  if (!drag || Math.abs(drag.effect / pushed) < 0.1) return first;
  return `${first} ${t("On the other side, {cause}.", { cause: cause(drag, nameOf, t) })}`;
}

const MARKETS = [
  ["stocks", (r) => r.item.symbol || r.item.class === "Stock", {
    shut: "The stock exchange is closed. This is the move of its last session, {date}.",
    quiet: "No new share price since {date}, so this is that session's move.",
  }],
  ["gold_fx", (r) => !r.item.symbol && ["Gold", "Cash"].includes(r.item.class), {
    shut: "The gold and currency market is closed. This is the move of its last session, {date}.",
    quiet: "No new gold or currency price since {date}, so this is that session's move.",
  }],
];

/** Under "Today": which markets are showing an older day's move, and which day. */
export function sessionNotes({ rows, markets, today }, t) {
  if (!today) return [];
  return MARKETS.flatMap(([key, belongs, text]) => {
    const days = rows.filter((r) => r.effects.day != null && r.session && belongs(r)).map((r) => r.session).sort();
    const last = days.at(-1);
    if (!last || last >= today) return [];
    const shut = (markets || []).find((m) => m.market === key)?.open === false;
    return [t(shut ? text.shut : text.quiet, { date: isolate(date(last)) })];
  });
}

/** How much of a coin's move gold alone would make, or of gold's the dollar. */
export function besideNote(row, period, t) {
  const other = row.beside?.[period];
  const effect = row.effects[period];
  if (!other || !effect || Math.abs(other.change) < 0.00005) return null;
  const vars = { name: t(BESIDE[other.key] || other.key), pct: signedPct2(other.change) };
  if (other.effect > 0 !== effect > 0) return t("{name} moved {pct} over the same days, the other way.", vars);
  if (Math.abs(other.effect) > Math.abs(effect)) return t("{name} moved {pct} over the same days, more than this did.", vars);
  return t("{name} moved {pct} over the same days. That alone would be {part} of this {total}.", {
    ...vars, part: signedNumber(other.effect), total: signedNumber(effect),
  });
}

/**
 * The exchange lowers a share's price on the day of a dividend or new shares.
 * Only Today's change is known to leave that cut out: in the stored adjusted
 * closes of the longer periods the cut can still sit weeks before its real day.
 */
export function adjustedNote(row, period, t) {
  const since = row.changes[period]?.since;
  const day = since && row.session
    && (row.company?.adjusted_on || []).filter((d) => d > since && d <= row.session).at(-1);
  if (!day) return null;
  return t(
    period === "day"
      ? "On {date} the exchange lowered its price for a dividend or a capital increase. That cut is not part of this change."
      : "On {date} the exchange lowered its price for a dividend or a capital increase.",
    { date: isolate(date(day)) },
  );
}
