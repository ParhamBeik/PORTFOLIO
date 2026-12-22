// The one way to put something into a portfolio.
//
// It replaced a form that asked the user to pick from Trade / Cash / Opening and
// then Buy / Sell / Deposit / Withdrawal / Opening cash / Opening position —
// eleven pieces of internal vocabulary, in two dropdowns, with nothing on screen
// explaining which combination meant what. This asks the same questions in the
// order a person actually knows the answers: what kind of thing, which one, what
// happened to it, how much, at what price — then shows the sentence it is about
// to record before recording it.
//
// Domain kinds never reach the screen. `ACTIONS` is the only place a plain-
// language choice is mapped onto a LedgerEntry kind.
import { useEffect, useMemo, useState } from "react";
import {
  addProperty,
  createLedgerEntry,
  ensureAsset,
  getPerformance,
  latestPrices,
  listAssets,
  searchAssetCatalog,
  trade,
  updateHolding,
} from "../api.js";
import { useApi } from "../useApi.js";
import { translate, useLang, useT } from "../i18n.js";
import {
  Badge,
  Button,
  ErrorState,
  Field,
  Input,
  JalaliDateField,
  Loading,
  Modal,
  Select,
} from "./ui.jsx";
import { area, catalogLabel, isolate, isWholeUnit, nativeName, perSqm, toman } from "../format.js";
import { jalaliLabel, toJalali } from "../jalali.js";
import { QUANTITY_MIN, positive, quantityError, validQuantity } from "../quantity.js";

// Mirrors SEARCH_LIMIT in backend/portfolio/services/catalog.py. Only used to
// decide whether to tell the user the list was cut short.
const CATALOG_PAGE_SIZE = 40;

// Asset classes as the user thinks of them, in the order they are usually held.
// `match` reads the catalog's `asset_class`, which is the API's own vocabulary.
const CATEGORIES = [
  { value: "Gold", label: "Gold & coins", hint: "Coins, bars, gold by the gram" },
  { value: "Cash", label: "Currency & cash", hint: "Dollars, euros, Tether" },
  { value: "Stock", label: "Stocks", hint: "Shares listed on the exchange" },
  { value: "Crypto", label: "Crypto", hint: "Coins and tokens" },
  { value: "Real Estate", label: "Property", hint: "A home, a shop, land" },
  { value: "__cash_move", label: "Money in or out", hint: "A deposit or a withdrawal" },
];

// Plain language on the left, the ledger's own vocabulary on the right.
const ACTIONS = {
  buy: { label: "I bought it", hint: "Adds to what you hold" },
  sell: { label: "I sold it", hint: "Reduces what you hold" },
  opening_position: {
    label: "I already own it",
    hint: "Records the position without a purchase",
  },
  valuation_mark: {
    label: "Its value changed",
    hint: "Records what it is worth now, dated",
  },
  deposit: { label: "Money in", hint: "Cash added to this portfolio" },
  withdrawal: { label: "Money out", hint: "Cash taken out" },
  dividend: { label: "I received a dividend", hint: "Cash paid by this asset" },
  fee: { label: "I paid a fee", hint: "A portfolio cost with no asset quantity" },
  rights_issue: { label: "It gave me extra shares", hint: "A non-cash capital increase" },
};

function actionsFor(asset, isNewProperty) {
  if (isNewProperty) return ["opening_position"];
  // Property is revalued, never traded — the backend refuses a house on the trade
  // endpoint, and selling one means removing the holding, which is a Holdings
  // action. Offering "I sold it" here would open a path that cannot complete.
  if (asset?.is_house) return ["valuation_mark"];
  return ["buy", "sell", "opening_position", ...(asset?.asset_class === "Stock" ? ["dividend", "rights_issue"] : [])];
}

// Which screens this particular entry needs. A cash movement has no asset to
// pick, so it does not show a step that would only ever be empty.
/**
 * The line under a catalog row: its English name when the label is Persian,
 * and where its price comes from. The provider's code (IR_COIN_EMAMI) is ours,
 * not the reader's.
 */
function choiceHint(a, lang) {
  const english = a.name && a.name !== catalogLabel(a) && /[A-Za-z]/.test(a.name) ? a.name : "";
  // A Persian reader already has the Persian label; the English name is for
  // everyone else.
  const source = translate(a.is_manual ? "You set the price" : "Market price", lang);
  return english && lang !== "fa" ? `${english} · ${source.toLowerCase()}` : source;
}

const stepsFor = (isCashMove) =>
  isCashMove
    ? ["category", "action", "amount", "review"]
    : ["category", "asset", "action", "amount", "review"];

const count = (n) => n.toLocaleString("en-US", { maximumFractionDigits: 6 });

/** A big, obvious choice tile — the step-1 and step-3 control. */
function Choice({ label, hint, title, selected, onClick, testId, disabled = false }) {
  const t = useT();
  return (
    <button
      type="button"
      onClick={onClick}
      // The coin's own name, for the reader who knows it in Persian and not in
      // English. Only set when it says something the label does not.
      title={title || undefined}
      // Picking a catalog row POSTs to mint the asset. Leaving the tile live
      // during that round trip let a double-click fire two creates for one
      // instrument, and the second came back a 500.
      disabled={disabled}
      aria-pressed={selected}
      data-testid={testId}
      className={`w-full rounded-lg border px-4 py-3 text-left transition-colors disabled:cursor-not-allowed disabled:opacity-60 ${
        selected
          ? "border-accent bg-accent/10"
          : "border-border bg-panel-2 hover:border-accent/50"
      }`}
    >
      <div className="text-sm font-medium">{t(label)}</div>
      {hint && <div className="mt-0.5 text-xs text-muted">{t(hint)}</div>}
    </button>
  );
}

function Step({ n, of, title, children }) {
  const t = useT();
  return (
    <div className="space-y-3">
      <div className="flex items-center gap-2">
        <Badge variant="neutral">
          {t("Step {n} of {of}", { n, of })}
        </Badge>
        <span className="text-sm font-medium">{t(title)}</span>
      </div>
      {children}
    </div>
  );
}


export default function AddTransactionDialog({
  accountId,
  accounts = [],
  onClose,
  onSaved,
  holdings = [],
}) {
  const t = useT();
  const lang = useLang();
  const assets = useApi(listAssets, []);
  const [step, setStep] = useState(0);
  const [category, setCategory] = useState("");
  const [query, setQuery] = useState("");
  const [debounced, setDebounced] = useState("");
  const [picked, setPicked] = useState(null);
  const [assetKey, setAssetKey] = useState("");
  const [newProperty, setNewProperty] = useState(false);
  const [action, setAction] = useState("");
  const [form, setForm] = useState({
    name: "",
    quantity: "",
    areaSqm: "",
    pricePerSqm: "",
    // What it COST, as opposed to what it is worth. Only ever asked for a
    // position being declared rather than bought -- a buy states its price.
    purchasePricePerSqm: "",
    costBasis: "",
    amount: "",
    price: "",
    when: "",
    note: "",
  });
  const [ownPrice, setOwnPrice] = useState(false);
  // With one portfolio there is nothing to choose; asking anyway left Save
  // disabled for a reason the user could not see.
  const [formAccount, setFormAccount] = useState(() =>
    accounts.length === 1 ? String(accounts[0].id) : ""
  );
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState(null);
  const [success, setSuccess] = useState("");
  // Set when an entry was written but the dialog stayed open to explain
  // something about it, so the footer offers "Done" instead of a live Save.
  const [saved, setSaved] = useState(false);

  const targetAccountId = accountId ?? (formAccount ? Number(formAccount) : null);
  const targetAccount = accounts.find((a) => a.id === targetAccountId);
  const set = (key) => (e) => setForm((f) => ({ ...f, [key]: e.target.value }));

  useEffect(() => {
    const t = setTimeout(() => setDebounced(query.trim()), 200);
    return () => clearTimeout(t);
  }, [query]);

  const searchingCatalog = !!category && category !== "Real Estate" && category !== "__cash_move";
  const catalogHits = useApi(
    () => searchAssetCatalog(category, debounced),
    [category, debounced],
    { enabled: searchingCatalog },
  );

  // Memoized because `options` below depends on it: `assets.data || []` is a
  // fresh array on every render while the fetch is in flight, which made that
  // memo recompute the whole option list on each keystroke.
  const catalog = useMemo(() => assets.data || [], [assets.data]);
  const asset = picked || catalog.find((a) => a.key === assetKey) || null;
  const isCashMove = category === "__cash_move";
  const isProperty = category === "Real Estate";
  const holding = holdings.find(
    (h) => h.asset_key === assetKey && (h.account_id ?? accountId) === targetAccountId
  );

  // Properties are minted per holding, so the catalog carries every property the
  // user owns anywhere. Only the ones held in the portfolio being edited can be
  // revalued here -- the others have no holding row to write the mark against.
  const options = useMemo(() => {
    const inClass = catalog.filter((a) => a.asset_class === category);
    if (category === "Real Estate") {
      const held = new Set(
        holdings
          .filter((h) => (h.account_id ?? accountId) === targetAccountId)
          .map((h) => h.asset_key)
      );
      return inClass.filter((a) => held.has(a.key));
    }
    if (searchingCatalog && catalogHits.loading) return [];
    const remote = catalogHits.data;
    if (Array.isArray(remote)) return remote;
    return inClass;
  }, [catalog, category, holdings, accountId, targetAccountId, searchingCatalog, catalogHits.data, catalogHits.loading]);
  const available = actionsFor(asset, newProperty);

  // Manual assets have no feed, so their price is something only the user knows.
  // Everything else is priced from the market for the chosen date unless the user
  // explicitly overrides it.
  const selling = action === "sell";
  const prices = useApi(latestPrices, [], { enabled: selling });
  const performance = useApi(() => getPerformance(targetAccountId), [targetAccountId], {
    enabled: selling && !!targetAccountId,
  });
  // A sale starts from the price now. A back-dated one starts empty, because
  // today's price is the wrong number for it and the server knows that day's.
  const priceNow = Number(prices.data?.[assetKey]);
  const suggested = selling && !form.when && priceNow > 0 ? String(Number(priceNow.toFixed(4))) : "";
  const price = selling && !ownPrice ? suggested : form.price;
  // What is on screen is what gets recorded, so a price the user can see is sent.
  const priceIsMine = !!asset?.is_manual || ownPrice || !!suggested;
  const held = Number(holding?.quantity || 0);
  const costUnknown = selling && performance.data?.assets?.[assetKey]?.cost_basis_known === false;
  // The exchange quotes stocks in Rial and the backend stores that verbatim;
  // every other asset is Toman. `tse_symbol` is the same discriminator the
  // server uses (marketdata.currency.is_tse_priced), so the two cannot drift.
  // Stocks are quoted in Rial on the exchange and stored that way; everything
  // else is Toman. Labelling both "Toman" made a user type a tenth of the real
  // price, and the cost basis came out 10x low against a Rial market price.
  const priceIsRial = !!asset?.tse_symbol;
  const priceUnitLabel = priceIsRial ? "Rial" : "Toman";
  // A manual asset is asked for its price even when nothing was traded: it has
  // no feed, so if the user does not state a value it has none at all and lands
  // in the portfolio worth nothing. Market-priced assets skip the question on
  // "I already own it" because the market answers it.
  const needsPrice =
    !isCashMove && !isProperty && !newProperty &&
    (action === "buy" || action === "sell" ||
      (action === "opening_position" && !!asset?.is_manual));
  // Only the kinds that record something ALREADY OWNED, which is the same set
  // the server accepts a declared basis on (`ledger.COST_BASIS_KINDS`). A buy
  // states what it cost in its own price field; asking twice would leave two
  // answers and no rule for which the P&L believes.
  const asksCostBasis =
    !isCashMove &&
    (action === "opening_position" || newProperty || action === "valuation_mark");

  const steps = stepsFor(isCashMove);
  const current = steps[step];
  const stepNumber = step + 1;
  const totalSteps = steps.length;

  const reset = () => {
    setAssetKey("");
    setPicked(null);
    setQuery("");
    setDebounced("");
    setNewProperty(false);
    setAction("");
    setOwnPrice(false);
    setForm({
      name: "", quantity: "", areaSqm: "", pricePerSqm: "", purchasePricePerSqm: "",
      amount: "", price: "", costBasis: "", when: "", note: "",
    });
  };

  const pickCategory = (value) => {
    setCategory(value);
    reset();
    setError(null);
    // Advancing by name rather than by number: a cash movement's second screen is
    // the action, everything else's is the asset picker.
    setStep(1);
  };

  const pickAsset = (key, asNewProperty = false, row = null) => {
    setAssetKey(key);
    setPicked(row && row.key === key ? row : null);
    setNewProperty(asNewProperty);
    setOwnPrice(false);
    const next = actionsFor(row || catalog.find((a) => a.key === key), asNewProperty);
    setAction(next[0]);
    setStep(steps.indexOf("action"));
  };

  const chooseRow = async (row) => {
    if (row.key) {
      pickAsset(row.key, false, row);
      return;
    }
    setBusy(true);
    setError(null);
    try {
      const created = await ensureAsset(row.source, row.symbol);
      pickAsset(created.key, false, created);
    } catch (e) {
      setError(e);
    } finally {
      setBusy(false);
    }
  };

  const canContinue = () => {
    if (!targetAccountId) return false;
    if (current === "category") return !!category;
    if (current === "asset") return !!assetKey || newProperty;
    if (current === "action") return !!action && (action !== "sell" || Number(holding?.quantity || 0) > 0);
    if (current === "amount") {
      if (isCashMove) return positive(form.amount);
      if (action === "dividend" || action === "fee") return positive(form.amount);
      if (newProperty) {
        return !!form.name.trim() && positive(form.areaSqm) && positive(form.pricePerSqm);
      }
      if (asset?.is_house) return positive(form.pricePerSqm);
      return validQuantity(form.quantity, { step: asset?.quantity_step }) && (action !== "sell" || Number(form.quantity) <= Number(holding?.quantity || 0));
    }
    return true;
  };

  const canSave = () => {
    if (!targetAccountId) return false;
    // A revaluation writes to a holding row; without one there is nothing to mark.
    if (asset?.is_house && !newProperty && !holding) return false;
    return !needsPrice || !priceIsMine || positive(price);
  };

  // A stock's unit price is Rial, so the total is Rial/10. Printing both with
  // toman() overstated a stock purchase tenfold on the confirmation screen.
  const lineTotal = (Number(form.quantity) * Number(price)) / (priceIsRial ? 10 : 1);

  // One template per sentence shape, so Persian can put the verb, the
  // quantity and the date where its grammar wants them.
  const summary = () => {
    // `form.when` is already the instant the chosen day starts in Tehran, so it
    // is printed back on the calendar it was picked on, not the browser's.
    const today = !form.when;
    const when = today ? "" : jalaliLabel(toJalali(new Date(form.when)));
    // Named exactly as the tile the user just clicked, coin included.
    const name = newProperty ? (form.name ? isolate(form.name) : t("the property")) : isolate(catalogLabel(asset || {}));
    if (isCashMove) {
      const key = { deposit: "Add {amount}", fee: "Pay {amount}" }[action] || "Take out {amount}";
      return t(today ? `${key} — today.` : `${key} — {when}.`, { amount: toman(form.amount), when });
    }
    if (isProperty || newProperty || asset?.is_house) {
      const sqm = form.areaSqm || holding?.area_sqm;
      const value = Number(sqm || 0) * Number(form.pricePerSqm || 0) * 1e6;
      return t("{name}: {area} at {perSqm} — {value}, as of {when}.", {
        // Isolated, or "80 m²" and "100,000,000 T / m²" reorder inside a Persian sentence.
        name, area: isolate(area(sqm)), perSqm: isolate(perSqm(Number(form.pricePerSqm || 0) * 1e6)),
        value: toman(value), when: today ? t("today") : when,
      });
    }
    if (action === "dividend") {
      return t("Record {amount} dividend from {name} — {when}.", { amount: toman(form.amount), name, when: today ? t("today") : when });
    }
    if (action === "rights_issue") {
      return t("Record {q} extra {name} shares — {when}.", { q: form.quantity, name, when: today ? t("today") : when });
    }
    if (action === "opening_position") {
      // The server pins an opening to the tracking start, whatever day was picked.
      const start = targetAccount?.tracking_started_at;
      const asOf = start ? jalaliLabel(toJalali(new Date(start))) : today ? t("today") : when;
      // An opening adds to what is held; "already hold 50" read as replacing 100,000.
      if (held > 0) {
        return t("Add {q} {name} you already owned — {total} in all, as of {when}.", {
          q: form.quantity, name, when: asOf,
          total: (held + Number(form.quantity || 0)).toLocaleString("en-US", { maximumFractionDigits: 6 }),
        });
      }
      return t("Record that you already hold {q} {name} — as of {when}.", { q: form.quantity, name, when: asOf });
    }
    const verb = t({ buy: "Buy", sell: "Sell" }[action] || "Record");
    const vars = { verb, q: form.quantity, name, when };
    if (priceIsMine && !price) {
      // "at today's market price" was wrong the moment the box was ticked.
      return t(action === "sell" ? "{verb} {q} {name} — enter the price you sold at." : "{verb} {q} {name} — enter the price you paid.", vars);
    }
    if (priceIsMine && price) {
      // "now" reads as a time, not a date: "at the market price for that
      // date — now" was the sentence this used to print for the commonest case.
      Object.assign(vars, { price: Number(price).toLocaleString(), unit: t(priceUnitLabel), total: toman(lineTotal) });
      return t(today ? "{verb} {q} {name} at {price} {unit} each — {total}." : "{verb} {q} {name} on {when} at {price} {unit} each — {total}.", vars);
    }
    return t(today ? "{verb} {q} {name} at today's market price." : "{verb} {q} {name} on {when} at that day's market price.", vars);
  };

  const submit = async () => {
    if (!targetAccountId || busy) return;
    setBusy(true);
    setError(null);
    setSuccess("");
    const occurredAt = form.when || null;
    try {
      if (isCashMove) {
        await createLedgerEntry(targetAccountId, {
          kind: action,
          amount_tomans: form.amount,
          note: form.note,
          ...(occurredAt ? { occurred_at: occurredAt } : {}),
        });
      } else if (newProperty) {
        await addProperty(targetAccountId, {
          name: form.name,
          areaSqm: form.areaSqm,
          pricePerSqmMillion: form.pricePerSqm,
          purchasePricePerSqmMillion: form.purchasePricePerSqm,
          ...(occurredAt ? { occurredAt } : {}),
        });
      } else if (asset?.is_house && action === "valuation_mark") {
        // A revaluation is a dated mark on the holding, not a trade — houses are
        // not tradeable and the backend refuses them on the trade endpoint.
        await updateHolding(targetAccountId, holding.id, {
          pricePerSqmMillion: form.pricePerSqm,
          areaSqm: form.areaSqm || holding.area_sqm,
          // Only sent when stated. A revaluation that says nothing about the
          // purchase price must LEAVE the one on record, not restate it as
          // today's figure -- marks replace the mark, not the acquisition.
          purchasePricePerSqmMillion: form.purchasePricePerSqm,
          ...(occurredAt ? { occurredAt } : {}),
        });
      } else if (["opening_position", "valuation_mark", "dividend", "rights_issue"].includes(action)) {
        const created = await createLedgerEntry(targetAccountId, {
          kind: action === "valuation_mark" ? "opening_position" : action,
          asset_key: assetKey,
          // A dividend is an amount, not a quantity — its step never fills
          // `form.quantity`. The serializer's `required=False` permits an
          // ABSENT key, not an empty one, so sending "" 400s every dividend.
          ...(action === "dividend"
            ? { amount_tomans: form.amount }
            : { quantity: form.quantity }),
          note: form.note,
          ...(priceIsMine && form.price ? { unit_price_tomans: form.price } : {}),
          ...(asksCostBasis && form.costBasis
            ? { cost_basis_tomans: form.costBasis }
            : {}),
          ...(occurredAt ? { occurred_at: occurredAt } : {}),
        });
        if (
          action === "opening_position" &&
          occurredAt &&
          created?.occurred_at &&
          new Date(created.occurred_at).getTime() !== new Date(occurredAt).getTime()
        ) {
          setSuccess(
            `This portfolio already has a shared opening timestamp, so the position was recorded at ${jalaliLabel(
              toJalali(new Date(created.occurred_at))
            )}, not the date selected. Use dated purchases when you need multi-year history.`
          );
          // The entry IS written; the dialog stays open only to explain what
          // happened to the date. Leaving Save armed invited a second click,
          // and nothing constrains a duplicate opening position.
          setSaved(true);
          await onSaved?.();
          return;
        }
      } else {
        await trade(targetAccountId, {
          assetKey,
          side: action,
          quantity: form.quantity,
          note: form.note,
          timestamp: occurredAt,
          priceTomans: priceIsMine ? price : null,
        });
      }
      await onSaved?.();
      onClose();
    } catch (e) {
      setError(e);
    } finally {
      setBusy(false);
    }
  };

  const back = () => setStep((s) => Math.max(0, s - 1));

  return (
    <Modal
      title="Add to this portfolio"
      onClose={onClose}
      // Past the first step a stray tap outside would throw away what was entered.
      keepOnBackdrop={step > 0 && !saved}
      testId="add-transaction"
      size="wide"
      footer={
        <>
          {/* Kept in the layout on the first step so Continue does not jump sides. */}
          <Button onClick={back} disabled={step === 0 || busy || saved} className={step === 0 ? "invisible" : ""} data-testid="add-transaction-back">
            Back
          </Button>
          {saved ? (
            <Button variant="primary" onClick={onClose} data-testid="add-transaction-done">
              Done
            </Button>
          ) : current !== "review" ? (
            <Button
              variant="primary"
              disabled={!canContinue() || busy}
              onClick={() => setStep((s) => s + 1)}
              data-testid="add-transaction-next"
            >
              Continue
            </Button>
          ) : (
            <Button
              variant="primary"
              disabled={busy || !canSave()}
              onClick={submit}
              data-testid="add-transaction-save"
            >
              {busy ? "Saving…" : "Save"}
            </Button>
          )}
        </>
      }
    >
      <div className="space-y-4">
        {error && <ErrorState error={error} testId="add-transaction-error" />}
        {success && (
          <p role="status" className="text-sm text-[var(--c-warn-text)]" data-testid="add-transaction-success">
            {success}
          </p>
        )}

        {/* One portfolio is preselected and needs no picker; its name is
            already on the line below. */}
        {accountId == null && accounts.length > 1 && targetAccountId && (
          <Select
            label="Portfolio"
            data-testid="add-transaction-account"
            value={formAccount}
            onChange={(e) => setFormAccount(e.target.value)}
            className="w-full"
          >
            <option value="">{t("Which portfolio?")}</option>
            {accounts.map((a) => (
              <option key={a.id} value={a.id}>{a.name}</option>
            ))}
          </Select>
        )}

        {/* With several portfolios and none in scope, where it goes is the first
            question, asked as tiles like every other step. It used to be a
            select above step 1 that nothing required: three taps in, the
            amount step refused to continue for a reason off the top of the
            screen. */}
        {!targetAccountId && (
          <Step n={1} of={totalSteps + 1} title="Which portfolio?">
            <div className="grid gap-2 sm:grid-cols-2">
              {accounts.map((a) => (
                <Choice
                  key={a.id}
                  label={a.name}
                  hint={a.goal || undefined}
                  selected={false}
                  onClick={() => setFormAccount(String(a.id))}
                  testId={`add-transaction-portfolio-${a.id}`}
                />
              ))}
            </div>
          </Step>
        )}
        {/* One context line: where this goes, and how much of it is held. */}
        {targetAccount && (
          <p className="text-sm text-muted">
            <span data-testid="add-transaction-portfolio">{targetAccount.name}</span>
            {!isCashMove && assetKey && !asset?.is_house && (
              <span data-testid="add-transaction-owned">
                {/* Named, so step 3 onward still says which asset this is. */}
                {" · "}<bdi>{catalogLabel(asset || picked || {})}</bdi>
                {" · "}{t("you hold {n}", { n: Number(holding?.quantity || 0).toLocaleString() })}
              </span>
            )}
          </p>
        )}
        {action === "sell" && Number(form.quantity) > Number(holding?.quantity || 0) && <p role="alert" className="text-start text-sm text-[var(--c-critical-text)]" data-testid="add-transaction-oversell">{t("You cannot sell more than you hold.")}</p>}
        {targetAccountId && current === "category" && (
          <Step n={stepNumber} of={totalSteps} title="What kind of thing is it?">
            <div className="grid gap-2 sm:grid-cols-2">
              {CATEGORIES.map((c) => (
                <Choice
                  key={c.value}
                  label={c.label}
                  hint={c.hint}
                  selected={category === c.value}
                  onClick={() => pickCategory(c.value)}
                  testId={`add-transaction-category-${c.value.replace(/\W+/g, "-").toLowerCase()}`}
                />
              ))}
            </div>
          </Step>
        )}

        {current === "asset" && (
          <Step n={stepNumber} of={totalSteps} title="Which one?">
            {searchingCatalog && (
              <Input
                label="Search the catalog"
                placeholder="Type a ticker or name"
                className="w-full"
                value={query}
                onChange={(e) => setQuery(e.target.value)}
                data-testid="add-transaction-asset-search"
              />
            )}
            {(assets.loading || (searchingCatalog && catalogHits.loading)) && <Loading />}
            {searchingCatalog && catalogHits.error && (
              <ErrorState
                error={catalogHits.error}
                onRetry={catalogHits.reload}
                testId="add-transaction-catalog-error"
              />
            )}
            {/* No scroller of its own: Modal's body already scrolls, and
                nesting a second one here left ~3 visible rows behind two
                scrollbars, with the search box sliding away from its results.
                Two columns because these rows are short and the list is long. */}
            <div className="grid gap-2 sm:grid-cols-2">
              {isProperty && (
                <Choice
                  label="Add a new property"
                  hint="Give it a name, its size, and the price per square meter"
                  selected={newProperty}
                  onClick={() => pickAsset("", true)}
                  testId="add-transaction-new-property"
                />
              )}
              {options.map((a) => (
                <Choice
                  key={a.key || `${a.source}:${a.symbol}`}
                  label={catalogLabel(a)}
                  title={nativeName(a)}
                  hint={choiceHint(a, lang)}
                  selected={!!a.key && assetKey === a.key}
                  onClick={() => chooseRow(a)}
                  disabled={busy}
                  testId={`add-transaction-asset-${a.key || `${a.source}-${a.symbol}`}`}
                />
              ))}
              {!assets.loading && !(searchingCatalog && catalogHits.loading) && !options.length && !isProperty && (
                <p className="text-sm text-muted" data-testid="add-transaction-asset-empty">
                  {t(debounced ? "Nothing matches that search." : "Nothing in this category yet.")}
                </p>
              )}
            </div>
            {/* The catalog is thousands of tickers and the response is capped.
                Without saying so, a full page reads as "this is everything"
                and the user concludes their stock is not supported. */}
            {searchingCatalog && options.length >= CATALOG_PAGE_SIZE && (
              <p className="text-xs text-muted" data-testid="add-transaction-asset-truncated">
                {t("Showing the first {n} matches. Type a ticker or name to narrow it down.", { n: CATALOG_PAGE_SIZE })}
              </p>
            )}
          </Step>
        )}

        {current === "action" && (
          <Step n={stepNumber} of={totalSteps} title="What happened?">
            <div className="space-y-2">
              {(isCashMove ? ["deposit", "withdrawal", "fee"] : available).map((k) => (
                <Choice
                  key={k}
                  label={ACTIONS[k].label}
                  hint={ACTIONS[k].hint}
                  selected={action === k}
                  // A single choice: picking it is the answer, so move on.
                  onClick={() => { setError(null); setOwnPrice(false); setAction(k); setStep((s) => s + 1); }}
                  disabled={k === "sell" && Number(holding?.quantity || 0) <= 0}
                  testId={`add-transaction-action-${k}`}
                />
              ))}
            </div>
          </Step>
        )}

        {current === "amount" && (
          <Step n={stepNumber} of={totalSteps} title="How much?">
            <div className="space-y-3">
              {newProperty && (
                <Field label="What do you call it?">
                  <Input
                    label="Property name"
                    placeholder={`${t("e.g.")} ${t("Home")}`}
                    className="w-full"
                    value={form.name}
                    onChange={set("name")}
                    data-testid="add-transaction-property-name"
                  />
                </Field>
              )}
              {isCashMove ? (
                <Field label="Amount (Toman)">
                  <Input
                    label="Amount"
                    type="number"
                    step="any"
                    className="w-full"
                    value={form.amount}
                    onChange={set("amount")}
                    data-testid="add-transaction-amount"
                  />
                </Field>
              ) : isProperty || newProperty || asset?.is_house ? (
                <>
                  <Field label="Size (square meters)">
                    <Input
                      label="Area"
                      type="number"
                      step="any"
                      placeholder={`${t("e.g.")} 91`}
                      className="w-full"
                      value={form.areaSqm || holding?.area_sqm || ""}
                      onChange={set("areaSqm")}
                      data-testid="add-transaction-area"
                    />
                  </Field>
                  <Field label="Price per square meter (millions of Toman)">
                    <Input
                      label="Price per square meter"
                      type="number"
                      step="any"
                      placeholder={`${t("e.g.")} 100`}
                      className="w-full"
                      value={form.pricePerSqm}
                      onChange={set("pricePerSqm")}
                      data-testid="add-transaction-price-per-sqm"
                    />
                  </Field>
                  {positive(form.pricePerSqm) && (
                    <p className="text-sm text-muted" data-testid="add-transaction-property-total">
                      {area(form.areaSqm || holding?.area_sqm)} × {perSqm(Number(form.pricePerSqm) * 1e6)}{" "}
                      ={" "}
                      <strong className="text-text">
                        {toman(
                          Number(form.areaSqm || holding?.area_sqm || 0) *
                            Number(form.pricePerSqm) * 1e6
                        )}
                      </strong>
                    </p>
                  )}
                </>
              ) : action === "dividend" || action === "fee" ? (
                <Field label="Amount (Toman)">
                  <Input
                    label="Amount"
                    type="number"
                    step="any"
                    className="w-full"
                    value={form.amount}
                    onChange={set("amount")}
                    data-testid="add-transaction-amount"
                  />
                </Field>
              ) : (
                <Field label="How many?">
                  <Input
                    label="Quantity"
                    type="number"
                    step={asset?.quantity_step || "any"}
                    min={isWholeUnit(asset?.quantity_step) ? 1 : QUANTITY_MIN}
                    className="w-full"
                    value={form.quantity}
                    onChange={set("quantity")}
                    data-testid="add-transaction-quantity"
                  />
                  {quantityError(form.quantity, { step: asset?.quantity_step }) && (
                    <p
                      className="mt-1 text-xs text-critical"
                      data-testid="add-transaction-quantity-error"
                    >
                      {quantityError(form.quantity, { step: asset?.quantity_step })}
                    </p>
                  )}
                </Field>
              )}
              {/* The server pins an opening to the portfolio's tracking start, so a
                  calendar here would offer a choice that is silently ignored. */}
              {targetAccount?.tracking_started_at && action === "opening_position" ? (
                <p className="text-xs text-muted" data-testid="add-transaction-opening-date">
                  {t(
                    // A property is only ever declared, so there is no "I bought it" to point to.
                    isProperty || newProperty || asset?.is_house
                      ? "Recorded from this portfolio's tracking start, {date}."
                      : "Recorded from this portfolio's tracking start, {date}. To keep an older date, choose “I bought it”.",
                    { date: jalaliLabel(toJalali(new Date(targetAccount.tracking_started_at))) }
                  )}
                </p>
              ) : (
                <Field label="When?">
                  <JalaliDateField
                    value={form.when}
                    onChange={(iso) => {
                      // An emptied price means "that day's market price" again.
                      if (selling && !form.price) setOwnPrice(false);
                      setForm((f) => ({ ...f, when: iso }));
                    }}
                    todayLabel="Recorded as of today"
                    testId="add-transaction-when"
                  />
                </Field>
              )}
            </div>
          </Step>
        )}

        {current === "review" && (
          <Step n={stepNumber} of={totalSteps} title="Check it over">
            <div className="space-y-3">
              {/* A warning, not a refusal: the ledger allows cash below zero, and an
                  extra zero is the mistake this catches. */}
              {isCashMove && action !== "deposit" && targetAccount?.cash_balance_tomans != null &&
                Number(form.amount) > Number(targetAccount.cash_balance_tomans) && (
                <p role="status" className="text-sm text-[var(--c-warn-text)]" data-testid="add-transaction-over-cash">
                  {t("This is more than the {cash} cash in this portfolio. Check the amount; you can still save it.", { cash: toman(targetAccount.cash_balance_tomans) })}
                </p>
              )}
              {needsPrice && (
                <>
                  {!asset?.is_manual && !selling && (
                    <label className="flex items-center gap-2 text-sm">
                      <input
                        type="checkbox"
                        checked={ownPrice}
                        onChange={(e) => setOwnPrice(e.target.checked)}
                        data-testid="add-transaction-own-price"
                      />
                      {t("I paid a different price than the market")}
                    </label>
                  )}
                  {priceIsMine || selling ? (
                    <Field
                      label={t("Price for one ({unit})", { unit: t(priceUnitLabel) })}
                      hint={!selling || (ownPrice && !price) ? undefined
                        : suggested && !ownPrice ? "This is the price now. Change it if you sold at another price."
                        : !price && !asset?.is_manual ? "Leave it empty to use the market price of that date."
                        : undefined}
                    >
                      <Input
                        label="Unit price"
                        type="number"
                        step="any"
                        className="w-full"
                        value={price}
                        onChange={(e) => {
                          // Emptying a sale's box on a past date goes back to that day's market price.
                          if (selling) setOwnPrice(e.target.value !== "" || !form.when);
                          set("price")(e);
                        }}
                        data-testid="add-transaction-price"
                      />
                      {!selling && Number(price) > 0 && Number(form.quantity) > 0 && (
                        <p className="mt-1 text-xs text-muted" data-testid="add-transaction-total">
                          {/* In Toman like the summary below it: a Rial total over a Toman
                              summary read as two different amounts. */}
                          {t("Total")}: {toman(lineTotal)}
                        </p>
                      )}
                    </Field>
                  ) : (
                    <p className="text-sm text-muted">
                      {t("The market price for that date will be used.")}
                    </p>
                  )}
                </>
              )}
              {selling && (
                <dl className="grid grid-cols-[1fr_auto] gap-x-4 gap-y-1 text-sm" data-testid="add-transaction-sale">
                  <dt className="text-muted">{t("You hold now")}</dt>
                  <dd className="text-end" data-testid="add-transaction-sale-held">{count(held)}</dd>
                  <dt className="text-muted">{t("Left after this sale")}</dt>
                  <dd className="text-end" data-testid="add-transaction-sale-left">{count(held - Number(form.quantity))}</dd>
                  <dt className="text-muted">{t("Money received")}</dt>
                  <dd className="text-end font-medium" data-testid="add-transaction-sale-money">
                    {Number(price) > 0 ? toman(lineTotal) : "—"}
                  </dd>
                </dl>
              )}
              {selling && targetAccount?.track_cash === false && (
                <p className="text-xs text-muted" data-testid="add-transaction-sale-no-cash">
                  {t("This portfolio does not track cash, so the money is not added to it.")}
                </p>
              )}
              {costUnknown && (
                <p className="text-sm text-[var(--c-warn-text)]" data-testid="add-transaction-sale-no-cost">
                  {t("What you paid for this is not recorded, so no profit or loss is shown for this sale.")}
                </p>
              )}
              {/* What was PAID, for something being declared rather than
                  bought. Without it an opening is cost-basis-unknown by
                  construction, so a portfolio assembled from things you
                  already own can only ever show a current value -- never a
                  gain. Optional, because "I do not remember" is a real answer
                  and the old behaviour is exactly what leaving it blank gives. */}
              {asksCostBasis && (
                <Field
                  label={
                    isProperty
                      ? "What did you pay per square meter? (millions of Toman, optional)"
                      : t("What did you pay for one? ({unit}, optional)", { unit: t(priceUnitLabel) })
                  }
                  hint="Lets the app show your profit or loss. Leave it blank if you would rather not say."
                >
                  <Input
                    label="Purchase price"
                    type="number"
                    step="any"
                    min="0"
                    className="w-full"
                    value={isProperty ? form.purchasePricePerSqm : form.costBasis}
                    onChange={set(isProperty ? "purchasePricePerSqm" : "costBasis")}
                    data-testid="add-transaction-cost-basis"
                  />
                </Field>
              )}
              {action === "opening_position" && targetAccount?.tracking_started_at && form.when && !isProperty && !newProperty && !asset?.is_house && (
                <p className="text-xs text-muted" data-testid="add-transaction-opening-note">
                  {t("This portfolio already has a tracking start, so this opening is recorded there. Choose “I bought it” to keep an older purchase date.")}
                </p>
              )}
              <Field label="Note (optional)">
                <Input
                  label="Note"
                  className="w-full"
                  value={form.note}
                  onChange={set("note")}
                  data-testid="add-transaction-note"
                />
              </Field>
              <div
                className="rounded-lg border border-border bg-panel-2 px-4 py-3 text-sm"
                data-testid="add-transaction-summary"
              >
                {summary()}
              </div>
            </div>
          </Step>
        )}
      </div>
    </Modal>
  );
}

