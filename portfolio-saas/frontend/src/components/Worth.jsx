import { createContext, useContext } from "react";
import { valuation, valuationChanges } from "../api.js";
import { num, signedNumber, signedPct2 } from "../format.js";
import { useT } from "../i18n.js";
import { useApi } from "../useApi.js";
import { usePortfolio } from "./PortfolioContext.jsx";
import { toneClass, toneFor } from "./ui.jsx";

const WorthContext = createContext(null);
const POLL = { pollMs: 60000 };

/**
 * An answer, only while it is the answer for the portfolio on screen. `useApi`
 * keeps the previous one during the next request, and the previous portfolio's
 * total under this portfolio's name is a wrong number.
 */
export const inScope = (state, scope) =>
  state.data && state.data.scope !== scope
    ? { ...state, data: null, error: null, loading: true }
    : state;

export const tagged = (request, scope) => request.then((data) => ({ ...data, scope }));

/**
 * The valuation and the per-holding changes, fetched once for the worth bar and
 * the page under it, so the two cannot show different numbers.
 */
export function WorthProvider({ enabled = true, children }) {
  const { activeId, basis, revision = 0 } = usePortfolio();
  // The first load of the account list is revision 1 and changes nothing here;
  // a later one means something was added, edited or removed.
  const edits = Math.max(revision, 1);
  const worth = useApi(() => tagged(valuation(activeId, basis), activeId), [activeId, basis, edits], { ...POLL, enabled });
  const changes = useApi(() => tagged(valuationChanges(activeId), activeId), [activeId, edits], { ...POLL, enabled });
  return (
    <WorthContext.Provider value={{ worth: inScope(worth, activeId), changes: inScope(changes, activeId) }}>
      {children}
    </WorthContext.Provider>
  );
}

export function useWorth() {
  const value = useContext(WorthContext);
  if (!value) throw new Error("useWorth must be used within WorthProvider");
  return value;
}

/** One currency of the total. No rate is "—" and a word why, never a zero. */
function Total({ label, value, mark = "", known, className, valueClass, testId }) {
  const t = useT();
  const missing = known && value == null;
  return (
    <div className={className}>
      <div className="text-[13px] leading-5 text-muted">
        {t(label)}
        {missing && <span> · {t("no rate")}</span>}
      </div>
      <div className={`leading-tight ${valueClass}`} data-testid={testId}>
        <bdi dir="ltr">{value == null ? "—" : `${mark}${num(value, 0)}`}</bdi>
      </div>
    </div>
  );
}

/**
 * What everything is worth, in three currencies, on every page about the
 * portfolio. It ignores the Toman / USD switch: it already shows both.
 */
export function WorthBar() {
  const t = useT();
  const { worth, changes } = useWorth();
  const totals = worth.data?.totals;
  const day = changes.data?.totals?.day;
  const failed = !worth.data && worth.error;
  const uncounted = day?.missing?.length || 0;
  return (
    <section className="worth-bar" aria-label={t("Total worth")} aria-busy={worth.loading && !worth.data} data-testid="worth-bar">
      <div className="mx-auto grid max-w-[1360px] grid-cols-[1fr_auto] items-center gap-x-6 gap-y-1.5 px-3 py-2.5 sm:px-7 md:flex md:gap-x-10">
        <Total
          label="Total worth, Toman"
          value={totals?.toman}
          valueClass="text-[23px] font-extrabold md:text-[28px]"
          testId="worth-toman"
        />
        <div className="col-span-2 row-start-2 flex gap-x-8 md:contents">
          <Total
            label="US dollar"
            value={totals?.usd}
            mark="$"
            known={Boolean(totals)}
            className="flex items-baseline gap-x-2 md:block"
            valueClass="text-base font-bold md:text-[23px]"
            testId="worth-usd"
          />
          <Total
            label="Euro"
            value={totals?.eur}
            mark="€"
            known={Boolean(totals)}
            className="flex items-baseline gap-x-2 md:block"
            valueClass="text-base font-bold md:text-[23px]"
            testId="worth-eur"
          />
        </div>
        <div className="text-end md:ms-auto" title={uncounted ? t("{n} holdings have no change to show for today and are not in this figure.", { n: uncounted }) : undefined}>
          <div className="text-[13px] leading-5 text-muted">{t("Today")}</div>
          <div
            className={`text-sm font-bold leading-tight md:text-lg ${toneClass(toneFor(day?.effect))}`}
            data-testid="worth-today"
          >
            {day?.effect == null ? "—" : (
              <bdi dir="ltr" className="inline-flex flex-wrap justify-end gap-x-2">
                <span>{signedNumber(day.effect)}</span>
                {day.change != null && <span>({signedPct2(day.change)})</span>}
              </bdi>
            )}
          </div>
        </div>
        {failed && (
          <button type="button" onClick={worth.reload} className="col-span-2 text-start text-[13px] text-[var(--c-critical-text)] underline underline-offset-2" data-testid="worth-retry">
            {t("The total did not load. Try again")}
          </button>
        )}
      </div>
    </section>
  );
}
