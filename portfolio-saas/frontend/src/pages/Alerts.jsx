import { useEffect, useRef, useState } from "react";
import {
  alertMessages, alertOptions, createAlert, deleteAlert, listAlerts, readAlertMessages, setAlertActive,
} from "../api.js";
import { refreshBell } from "../components/AlertBell.jsx";
import {
  Async, Badge, Button, Card, Empty, ErrorState, Field, Input, Modal, PageHeader, Select, Table,
} from "../components/ui.jsx";
import { assetLabel, dateTime, exactPrice, isolate, num } from "../format.js";
import { translate, useT } from "../i18n.js";
import { useApi } from "../useApi.js";

const UNITS = [["toman", "Toman"], ["rial", "Rial"]];
const KINDS = [
  ["price_above", "Price goes above a value"],
  ["price_below", "Price goes below a value"],
  ["daily_move", "Price moves by a percent in a day"],
  ["filing", "A company publishes a new filing"],
];
const isPrice = (kind) => kind === "price_above" || kind === "price_below";
const percent = (n) => `${num(n)}%`;

/** What an alert waits for, in one sentence. */
function rule(alert) {
  if (alert.kind === "filing") {
    return alert.symbol
      ? translate("New filing from {name}", undefined, { name: isolate(alert.symbol) })
      : translate("New filing from any company you hold or watch");
  }
  const name = isolate(assetLabel(alert.asset));
  if (alert.kind === "daily_move") {
    return translate("{name} moves {pct} or more in a day", undefined, { name, pct: isolate(percent(alert.percent)) });
  }
  return translate(alert.kind === "price_above" ? "{name} goes above {value}" : "{name} goes below {value}", undefined, {
    name, value: exactPrice(alert.threshold, alert.threshold_unit),
  });
}

/** What a message says happened, and the detail under it. */
function news(message) {
  if (message.kind === "filing") {
    return {
      text: message.filing
        ? translate("New filing from {name}", undefined, { name: isolate(message.filing.symbol) })
        : translate("A new filing was published"),
    };
  }
  const name = isolate(assetLabel(message.asset));
  const detail = translate("Price then: {value}", undefined, { value: exactPrice(message.price, message.asset?.quote_unit) });
  if (message.kind === "daily_move") {
    const change = Number(message.change_pct);
    return {
      text: translate(change > 0 ? "{name} rose {pct} in a day" : "{name} fell {pct} in a day", undefined, {
        name, pct: isolate(percent(Math.abs(change))),
      }),
      detail,
    };
  }
  return {
    text: translate(message.kind === "price_above" ? "{name} went above {value}" : "{name} went below {value}", undefined, {
      name, value: exactPrice(message.threshold, message.threshold_unit),
    }),
    detail,
  };
}

export default function Alerts() {
  const [creating, setCreating] = useState(false);
  // Deleting an alert takes its messages with it, so the inbox starts over.
  const [inboxKey, setInboxKey] = useState(0);
  const alerts = useApi(() => listAlerts(), [], { pollMs: 60000 });
  return (
    <>
      <PageHeader
        title="Alerts"
        actions={
          <Button variant="primary" onClick={() => setCreating(true)} data-testid="alerts-new">New alert</Button>
        }
      />
      <div className="space-y-6">
        <Inbox key={inboxKey} />
        <Card title="Your alerts" testId="alerts-list">
          <Async {...alerts} testId="alerts-list-body" shape="table">
            {(data) => (
              <AlertTable
                rows={data.results}
                onChange={alerts.reload}
                onDelete={() => {
                  alerts.reload();
                  setInboxKey((k) => k + 1);
                  refreshBell();
                }}
              />
            )}
          </Async>
        </Card>
      </div>
      {creating && (
        <NewAlert
          onClose={() => setCreating(false)}
          onCreated={() => {
            setCreating(false);
            alerts.reload();
          }}
        />
      )}
    </>
  );
}

/** Runs one request at a time and keeps what went wrong. */
function useAction() {
  const [error, setError] = useState(null);
  const [busy, setBusy] = useState(false);
  // A ref too: three taps land before React draws the disabled button.
  const inFlight = useRef(false);
  const act = async (work) => {
    if (inFlight.current) return;
    inFlight.current = true;
    setBusy(true);
    setError(null);
    try {
      await work();
    } catch (err) {
      setError(err);
    } finally {
      inFlight.current = false;
      setBusy(false);
    }
  };
  return { act, busy, error };
}

/* ---------------------------------------------------------------- messages */

/** Newest first. A fresh first page is laid over what is already on screen. */
export function mergeMessages(shown, page) {
  const oldest = page.results.at(-1)?.id;
  // More arrived than one page holds: older rows would leave a silent gap.
  if (!shown || (page.more && oldest > shown.items[0]?.id)) return { items: page.results, more: page.more };
  const byId = new Map([...shown.items, ...page.results].map((m) => [m.id, m]));
  return { items: [...byId.values()].sort((a, b) => b.id - a.id), more: shown.more };
}

function Inbox() {
  const t = useT();
  const latest = useApi(() => alertMessages(), [], { pollMs: 60000 });
  const [shown, setShown] = useState(null);
  const { act, busy, error } = useAction();
  useEffect(() => {
    if (latest.data) setShown((cur) => mergeMessages(cur, latest.data));
  }, [latest.data]);

  const markRead = (body, isRead) => act(async () => {
    await readAlertMessages(body);
    setShown((cur) => ({ ...cur, items: cur.items.map((m) => (isRead(m) ? { ...m, read: true } : m)) }));
    refreshBell();
  });
  const showOlder = () => act(async () => {
    const page = await alertMessages(shown.items.at(-1).id);
    setShown((cur) => ({ items: [...cur.items, ...page.results], more: page.more }));
  });

  const newest = shown?.items[0]?.id;
  return (
    <Card
      title="Messages"
      testId="alerts-messages"
      actions={shown?.items.some((m) => !m.read) && (
        <Button disabled={busy} onClick={() => markRead({ up_to: newest }, (m) => m.id <= newest)} data-testid="alerts-read-all">
          Mark all as read
        </Button>
      )}
    >
      {error && <div className="mb-3"><ErrorState error={error} testId="alerts-messages-error" /></div>}
      <Async {...latest} data={shown} error={shown ? null : latest.error} loading={!shown} testId="alerts-messages-body" shape="table">
        {({ items, more }) => items.length === 0 ? (
          <Empty testId="alerts-messages-empty">No messages yet. When one of your alerts goes off, it shows up here.</Empty>
        ) : (
          <>
            <ul className="divide-y divide-border">
              {items.map((m) => (
                <Message key={m.id} message={m} busy={busy} onRead={() => markRead({ ids: [m.id] }, (x) => x.id === m.id)} />
              ))}
            </ul>
            {more && (
              <div className="mt-3 text-center">
                <Button disabled={busy} onClick={showOlder} data-testid="alerts-older">{t("Show older messages")}</Button>
              </div>
            )}
          </>
        )}
      </Async>
    </Card>
  );
}

function Message({ message, busy, onRead }) {
  const t = useT();
  const { text, detail } = news(message);
  const { filing } = message;
  return (
    <li data-testid="alerts-message" data-read={message.read} className="flex flex-wrap items-start justify-between gap-x-4 gap-y-2 py-3 first:pt-0 last:pb-0">
      <div className="min-w-0 flex-1 basis-60">
        <div className="flex flex-wrap items-center gap-2">
          <span className={message.read ? "" : "font-semibold"}>{text}</span>
          {!message.read && <Badge variant="good">New</Badge>}
        </div>
        {filing && (
          <div className="mt-0.5 text-sm break-words">
            {filing.link
              ? <a href={filing.link} target="_blank" rel="noopener noreferrer" className="text-[var(--c-accent-text)] underline"><bdi>{filing.title}</bdi></a>
              : <bdi>{filing.title}</bdi>}
          </div>
        )}
        {/* Not a <p>: those take the direction of their first letter, and a line
            of isolated amounts and dates has none, so it sat on the wrong side. */}
        <div className="mt-0.5 text-xs text-muted">
          {detail && <>{detail} · </>}{isolate(dateTime(message.created_at))}
        </div>
      </div>
      {!message.read && (
        <Button disabled={busy} onClick={onRead} aria-label={`${t("Mark as read")}: ${text}`} data-testid="alerts-message-read">
          Mark as read
        </Button>
      )}
    </li>
  );
}

/* ------------------------------------------------------------------ alerts */

function AlertTable({ rows, onChange, onDelete }) {
  const t = useT();
  const { act, busy, error } = useAction();
  const remove = (alert) => {
    if (!window.confirm(translate("Delete the alert “{name}”? Its messages are deleted too.", undefined, { name: rule(alert) }))) return;
    act(async () => {
      await deleteAlert(alert.id);
      onDelete();
    });
  };
  const toggle = (alert) => act(async () => {
    await setAlertActive(alert.id, !alert.is_active);
    onChange();
  });
  return (
    <>
      {error && <div className="mb-3"><ErrorState error={error} testId="alerts-list-error" /></div>}
      <Table
        testId="alerts-table"
        mobileCards
        rows={rows}
        rowKey={(a) => a.id}
        empty="No alerts yet. Choose “New alert” to set the first one."
        columns={[
          {
            key: "rule",
            header: "Alert",
            mobile: "title",
            render: (a) => (
              <>
                {rule(a)}
                {a.is_active && a.already_past && isPrice(a.kind) && (
                  <p className="mt-0.5 text-xs font-normal text-muted">
                    {t("The price is already past this value. You will hear when it comes back and crosses again.")}
                  </p>
                )}
              </>
            ),
          },
          {
            key: "state",
            header: "Status",
            mobile: "value",
            render: (a) => <Badge variant={a.is_active ? "good" : "neutral"}>{a.is_active ? "On" : "Paused"}</Badge>,
          },
          {
            key: "price",
            header: "Price now",
            align: "right",
            mobile: "meta",
            render: (a) => (a.asset?.price ? exactPrice(a.asset.price, a.asset.quote_unit) : "—"),
          },
          {
            key: "actions",
            header: "",
            align: "right",
            mobile: "action",
            render: (a) => (
              <span className="inline-flex gap-1">
                <Button disabled={busy} onClick={() => toggle(a)} aria-label={`${t(a.is_active ? "Pause" : "Resume")}: ${rule(a)}`} data-testid={`alerts-toggle-${a.id}`}>
                  {a.is_active ? "Pause" : "Resume"}
                </Button>
                <Button variant="danger" disabled={busy} onClick={() => remove(a)} aria-label={`${t("Delete")}: ${rule(a)}`} data-testid={`alerts-delete-${a.id}`}>
                  Delete
                </Button>
              </span>
            ),
          },
        ]}
      />
    </>
  );
}

/* --------------------------------------------------------------- new alert */

function NewAlert({ onClose, onCreated }) {
  const options = useApi(() => alertOptions(), []);
  const { act, busy, error } = useAction();
  return (
    <Modal
      title="New alert"
      onClose={onClose}
      keepOnBackdrop
      testId="new-alert"
      footer={
        <>
          <Button onClick={onClose} disabled={busy}>Cancel</Button>
          <Button variant="primary" type="submit" form="new-alert-form" disabled={busy || !options.data} data-testid="new-alert-save">
            Save alert
          </Button>
        </>
      }
    >
      <Async {...options} testId="new-alert-body">
        {(data) => (
          <NewAlertForm
            options={data}
            onSubmit={(body) => act(async () => {
              await createAlert(body);
              onCreated();
            })}
          />
        )}
      </Async>
      {error && <div className="mt-4"><ErrorState error={error} testId="new-alert-error" /></div>}
    </Modal>
  );
}

function NewAlertForm({ options, onSubmit }) {
  const t = useT();
  const { companies } = options;
  // What the person owns comes first: that is what an alert is usually about.
  const assets = [...options.assets].sort((a, b) => b.held - a.held);
  const [kind, setKind] = useState("price_above");
  const [picked, setPicked] = useState(0);
  const [value, setValue] = useState("");
  const [unit, setUnit] = useState(null);
  const [company, setCompany] = useState("");

  const asset = assets[picked];
  // Until someone chooses, the unit the price itself is shown in.
  const chosenUnit = unit || asset?.quote_unit || "toman";
  const submit = (e) => {
    e.preventDefault();
    if (kind === "filing") {
      onSubmit({ kind, symbol: company });
      return;
    }
    const target = asset?.key ? { asset_key: asset.key } : { symbol: asset?.tse_symbol || "" };
    onSubmit({
      kind, ...target,
      ...(isPrice(kind) ? { threshold: value, threshold_unit: chosenUnit } : { percent: value }),
    });
  };
  const group = (held) => assets.map((a, i) => (a.held === held ? <option key={i} value={i}>{assetLabel(a)}</option> : null));

  return (
    <form id="new-alert-form" onSubmit={submit} className="space-y-4">
      <Field label="Tell me when">
        <Select
          label="Tell me when"
          className="w-full"
          data-autofocus
          data-testid="new-alert-kind"
          value={kind}
          onChange={(e) => { setKind(e.target.value); setValue(""); }}
        >
          {KINDS.map(([v, l]) => <option key={v} value={v}>{t(l)}</option>)}
        </Select>
      </Field>

      {kind === "filing" ? (
        <Field label="Company" hint={company ? undefined : "This follows your list: companies you buy or watch later are included."}>
          <Select label="Company" className="w-full" data-testid="new-alert-company" value={company} onChange={(e) => setCompany(e.target.value)}>
            <option value="">{t("Every company I hold or watch")}</option>
            {companies.map((c) => <option key={c} value={c}>{c}</option>)}
          </Select>
        </Field>
      ) : (
        <Field
          label="Asset"
          hint={asset?.price ? t("Price now: {value}", { value: exactPrice(asset.price, asset.quote_unit) }) : "No price for this one yet."}
        >
          <Select
            label="Asset"
            className="w-full"
            data-testid="new-alert-asset"
            value={picked}
            onChange={(e) => { setPicked(Number(e.target.value)); setUnit(null); }}
          >
            {assets.some((a) => a.held) && <optgroup label={t("What you hold")}>{group(true)}</optgroup>}
            <optgroup label={t("Other assets")}>{group(false)}</optgroup>
          </Select>
        </Field>
      )}

      {isPrice(kind) && (
        <Field label="Value|threshold" hint="You get one message when the price crosses this value. The next one can come only after the price has moved back by half a percent.">
          <div className="flex gap-2">
            <Input label="Value|threshold" inputMode="decimal" dir="ltr" required className="min-w-0 flex-1" value={value} onChange={(e) => setValue(e.target.value)} data-testid="new-alert-value" />
            <Select label="Unit of the value" value={chosenUnit} onChange={(e) => setUnit(e.target.value)} data-testid="new-alert-unit">
              {UNITS.map(([v, l]) => <option key={v} value={v}>{t(l)}</option>)}
            </Select>
          </div>
        </Field>
      )}
      {kind === "daily_move" && (
        <Field label="Percent, up or down" hint="Measured from yesterday’s last price. At most one message up and one down each day.">
          <Input label="Percent, up or down" inputMode="decimal" dir="ltr" required className="w-full" value={value} onChange={(e) => setValue(e.target.value)} data-testid="new-alert-percent" />
        </Field>
      )}
    </form>
  );
}
