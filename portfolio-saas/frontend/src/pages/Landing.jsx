import { useState } from "react";
import { Link } from "react-router-dom";
import { registrationStatus } from "../api.js";
import LanguageToggle from "../components/LanguageToggle.jsx";
import Logo from "../components/Logo.jsx";
import ThemeToggle from "../components/ThemeToggle.jsx";
import { Badge, Button, ButtonLink, Card, Delta, ErrorState, Table } from "../components/ui.jsx";
import { allocationByClass, jalaliDate, money, pctShare, quantity, signedPct, signedToman, toman } from "../format.js";
import { useT } from "../i18n.js";
import { useApi } from "../useApi.js";

// The public page at `/`. It loads before anything else a stranger needs, so
// it draws with the app's own primitives but never its charts, and it waits
// for no request.
//
// Every figure below is invented, round on purpose, and labelled as an example
// on screen. The right to show the market feed to people without an account is
// not confirmed, so nothing here may ever be filled from the API. Its Persian
// lives in i18n.fa.public.js, the only dictionary a first visit downloads.
const CASH = 50_000_000;
const HOLDINGS = [
  { key: "coin", label: "Emami coin", class: "Gold", quantity: 2, value: 200_000_000, status: "Live", tone: "good", age: "2 minutes ago" },
  { key: "dollar", label: "US dollar", class: "Cash", quantity: 1000, value: 100_000_000, status: "Live", tone: "good", age: "2 minutes ago" },
  { key: "stock", label: "Example stock", class: "Stock", quantity: 50_000, value: 100_000_000, status: "Last close", tone: "neutral", age: "Yesterday" },
  { key: "bitcoin", label: "Bitcoin", class: "Crypto", quantity: 0.01, value: 50_000_000, status: "Stale", tone: "warn", age: "3 hours ago" },
  { key: "home", label: "Apartment", class: "Real Estate", quantity: null, value: 500_000_000, status: "Manual", tone: "warn", age: "Your own estimate" },
];
const TOTAL = HOLDINGS.reduce((sum, h) => sum + h.value, CASH);
const ALLOCATION = allocationByClass(HOLDINGS, CASH);

// Two coins bought for 150 million, against the same 150 million elsewhere.
const PAID = 150_000_000;
const WORTH = HOLDINGS[0].value;
const ELSEWHERE = [
  { key: "stock", label: "Example stock", value: 225_000_000 },
  { key: "dollar", label: "US dollar", value: 180_000_000 },
  { key: "bitcoin", label: "Bitcoin", value: 160_000_000 },
];

const TRADES = [
  { key: "sell", when: "2026-10-05T09:00:00Z", kind: "Sell", tone: "critical", label: "Example stock", quantity: 10_000, value: 20_000_000, pnl: 4_000_000 },
  { key: "buy", when: "2026-06-10T09:00:00Z", kind: "Buy", tone: "good", label: "Emami coin", quantity: 2, value: PAID, pnl: null },
];

const LIMITS = [
  ["It does not tell you what to buy or sell.", "The figures describe what you own. They are not investment, tax or legal advice."],
  ["It does not hold your money or trade for you.", "You enter what you own yourself, or import it from a file. It does not place orders."],
  ["It does not hide a weak price.", "Prices can be late or missing. When one is, the page says so beside it."],
];

function Example({ title, text, testId, children }) {
  return (
    <Card title={title} subtitle={text} testId={testId} actions={<Badge>Example</Badge>}>
      {children}
    </Card>
  );
}

function NetWorth() {
  const t = useT();
  return (
    <Example title="Net worth" text="One total, and what it is made of." testId="landing-net-worth">
      <div className="tabular text-3xl font-semibold sm:text-4xl">{money(TOTAL)}</div>
      <ul className="mt-4 space-y-2 text-sm">
        {ALLOCATION.map((slice) => (
          <li key={slice.key} className="grid grid-cols-[6rem_1fr_3rem] items-center gap-3">
            <span>{t(CLASS_NAMES[slice.key])}</span>
            <span className="h-2 overflow-hidden rounded-full bg-panel-2" aria-hidden="true">
              <span
                className="block h-full rounded-full"
                style={{ width: `${(slice.value / TOTAL) * 100}%`, backgroundColor: slice.color }}
              />
            </span>
            <span className="tabular text-end text-muted">{pctShare(slice.value / TOTAL, 0)}</span>
          </li>
        ))}
      </ul>
    </Example>
  );
}

// `allocationByClass` names its groups when this module loads; the page can
// change language after that, so the name is looked up by key on each render.
const CLASS_NAMES = { Gold: "Gold", Cash: "Cash", Stock: "Stock", Crypto: "Crypto", "Real Estate": "Real Estate" };

function Prices() {
  const t = useT();
  return (
    <Example title="Current prices" text="Each price says how old it is." testId="landing-prices">
      <Table
        testId="landing-prices-table"
        caption="Current prices"
        mobileCards
        rowKey={(r) => r.key}
        rows={HOLDINGS}
        columns={[
          { key: "asset", header: "Asset", mobile: "title", render: (r) => t(r.label) },
          { key: "qty", header: "Quantity", align: "right", mobile: "meta", render: (r) => (r.quantity == null ? "—" : quantity(r.quantity, r.quantity < 1 ? "0.01" : "1")) },
          { key: "value", header: "Value", align: "right", mobile: "value", render: (r) => toman(r.value) },
          { key: "age", header: "Priced", mobile: "meta", render: (r) => t(r.age) },
          { key: "status", header: "Status", mobile: "meta", render: (r) => <Badge variant={r.tone}>{r.status}</Badge> },
        ]}
      />
    </Example>
  );
}

function Elsewhere() {
  const t = useT();
  return (
    <Example title="Same money elsewhere" text="Your purchase, replayed into something else." testId="landing-elsewhere">
      <p className="mb-3 text-sm text-muted">
        {t("Two coins bought for {paid} are worth {worth} today.", { paid: toman(PAID), worth: toman(WORTH) })}
      </p>
      <Table
        testId="landing-elsewhere-table"
        caption="Same money elsewhere"
        mobileCards
        rowKey={(r) => r.key}
        rows={ELSEWHERE}
        columns={[
          { key: "label", header: "Instead", mobile: "title", render: (r) => t(r.label) },
          { key: "value", header: "Worth today", align: "right", mobile: "value", render: (r) => toman(r.value) },
          { key: "lead", header: "Coins against it", align: "right", mobile: "meta", render: (r) => <Delta value={WORTH / r.value - 1} format={signedPct} /> },
        ]}
      />
    </Example>
  );
}

function Trades() {
  const t = useT();
  return (
    <Example title="Transactions" text="A dated record, on the Persian calendar." testId="landing-trades">
      <Table
        testId="landing-trades-table"
        caption="Transactions"
        mobileCards
        rowKey={(r) => r.key}
        rows={TRADES}
        columns={[
          { key: "when", header: "When", mobile: "meta", render: (r) => <span className="whitespace-nowrap">{jalaliDate(r.when)}</span> },
          { key: "kind", header: "What", mobile: "meta", render: (r) => <Badge variant={r.tone}>{r.kind}</Badge> },
          { key: "asset", header: "Asset", mobile: "title", render: (r) => t(r.label) },
          { key: "value", header: "Value", align: "right", mobile: "value", render: (r) => toman(r.value) },
          { key: "pnl", header: "P/L", align: "right", mobile: "meta", render: (r) => (r.pnl == null ? "—" : <Delta value={r.pnl} format={signedToman} />) },
        ]}
      />
    </Example>
  );
}

/**
 * Sign-in is always offered. Sign-up is offered only once the server has said
 * it is open: while that answer is on its way, or if it never comes, the page
 * says nothing about it rather than show a button that may fail. The line
 * keeps its height so the page does not move when the answer lands.
 */
function Access({ onDemo }) {
  const t = useT();
  const [opening, setOpening] = useState(false);
  const [error, setError] = useState(null);
  const { data } = useApi(registrationStatus, []);
  const open = data?.registration_open;
  const tryDemo = async () => {
    setOpening(true);
    setError(null);
    try {
      await onDemo();
    } catch (failure) {
      setError(failure);
      setOpening(false);
    }
  };
  return (
    <div className="mt-6">
      <div className="flex flex-wrap gap-3">
        {open === true && (
          <ButtonLink to="/signup" variant="primary" data-testid="landing-signup">Create account</ButtonLink>
        )}
        <ButtonLink to="/login" variant={open === true ? "ghost" : "primary"} data-testid="landing-signin">Sign in</ButtonLink>
        {data?.demo_open === true && (
          <Button onClick={tryDemo} disabled={opening} data-testid="landing-demo">
            {opening ? "Opening…" : "Look around an example"}
          </Button>
        )}
        <a href="#examples" className="inline-flex min-h-10 items-center px-1 text-sm text-[var(--c-accent-text)] underline underline-offset-2 sm:min-h-8" data-testid="landing-examples-link">
          {t("See examples")}
        </a>
      </div>
      <p role="status" className="mt-3 min-h-10 text-sm text-muted sm:min-h-5" data-testid="landing-registration">
        {open === false && t("New accounts are closed for now. If you already have one, you can sign in.")}
        {open === true && t("Holdings is free to use today.")}
      </p>
      {error && <ErrorState error={error} testId="landing-demo-error" />}
    </div>
  );
}

export default function Landing({ onDemo }) {
  const t = useT();
  return (
    <div data-testid="landing">
      <header className="app-header sticky top-0 z-20 border-b border-border">
        <div className="mx-auto flex max-w-5xl items-center gap-2 px-4 py-2">
          <span className="flex items-center gap-2 font-semibold">
            <Logo size={28} />
            <span>Holdings</span>
          </span>
          <div className="ms-auto flex items-center gap-2">
            <LanguageToggle />
            <ThemeToggle />
          </div>
        </div>
      </header>

      <main className="mx-auto max-w-5xl px-4">
        <section className="py-10 sm:py-16">
          <h1 className="max-w-2xl text-3xl leading-snug font-semibold sm:text-4xl sm:leading-snug">
            {t("Everything you own in Iran's markets, in one total")}
          </h1>
          <p className="mt-4 max-w-prose text-base leading-relaxed text-muted">
            {t("Holdings adds up your gold, currency, crypto, Tehran stocks, property and cash, in Toman or dollars, and keeps a dated record of every trade.")}
          </p>
          <p className="mt-2 max-w-prose text-base leading-relaxed text-muted">
            {t("It is for people whose savings are spread over several of these, and who want one clear number instead of a spreadsheet.")}
          </p>
          <Access onDemo={onDemo} />
        </section>

        <section id="examples" aria-labelledby="landing-examples-title" className="scroll-mt-16">
          <h2 id="landing-examples-title" className="text-xl font-semibold">{t("What you would see")}</h2>
          <p className="mt-2 max-w-prose text-sm text-muted" data-testid="landing-example-note">
            {t("Every name, amount and price here is made up for this page. None of it is a market price. T means Toman.")}
          </p>
          <div className="mt-4 grid items-start gap-4 lg:grid-cols-2">
            <NetWorth />
            <Elsewhere />
          </div>
          <div className="mt-4 grid gap-4">
            <Prices />
            <Trades />
          </div>
        </section>

        <section aria-labelledby="landing-limits-title" className="py-10 sm:py-14">
          <h2 id="landing-limits-title" className="text-xl font-semibold">{t("What it does not do")}</h2>
          <ul className="mt-4 grid gap-4 sm:grid-cols-3">
            {LIMITS.map(([title, text]) => (
              <li key={title} className="border-t border-border pt-3">
                <h3 className="font-medium">{t(title)}</h3>
                <p className="mt-1 text-sm leading-relaxed text-muted">{t(text)}</p>
              </li>
            ))}
          </ul>
          <p className="mt-6 max-w-prose text-sm text-muted">
            {t("You can export your data or delete your account at any time from the account menu.")}
          </p>
        </section>
      </main>

      <footer className="border-t border-border">
        <div className="mx-auto flex max-w-5xl flex-wrap items-center gap-x-5 gap-y-1 px-4 py-4 text-sm text-muted">
          <Link to="/privacy" className="inline-flex min-h-10 items-center underline" data-testid="landing-privacy">{t("Privacy")}</Link>
          <Link to="/terms" className="inline-flex min-h-10 items-center underline" data-testid="landing-terms">{t("Terms")}</Link>
          <span>{t("Informational use only. Not investment advice.")}</span>
        </div>
      </footer>
    </div>
  );
}
