import { Async, Card, Empty, Table } from "../../components/ui.jsx";
import { allocationByClass, money, pctShare } from "../../format.js";
import { useT } from "../../i18n.js";
import { Swatch } from "./shared.jsx";

/** Everything owned, split by type. Loans are named last and never get a share. */
export default function MoneyCard({ state }) {
  const t = useT();
  return (
    <Card title="Where your money is" testId="dashboard-allocation" className="min-w-0">
      <Async {...state} testId="dashboard-allocation-body" minHeight={260} shape="table">
        {(data) => {
          const groups = allocationByClass(data.items, data.cash_tomans);
          const loans = Number(data.total_liabilities) || 0;
          if (!groups.length && !loans) return <Empty>No priced holdings yet.</Empty>;
          const owned = groups.reduce((sum, g) => sum + g.value, 0);
          const rows = [...groups, ...(loans > 0 ? [{ key: "loans", name: t("Loans"), value: -loans, color: "var(--c-muted)", loan: true }] : [])];
          return (
            <>
              <div aria-hidden="true" className="mb-3 flex h-4 gap-0.5 overflow-hidden rounded-md" data-testid="dashboard-allocation-bar">
                {groups.map((g) => (
                  <span key={g.key} className="min-w-0.5" style={{ width: `${(g.value / owned) * 100}%`, background: g.color }} />
                ))}
              </div>
              <Table
                testId="dashboard-allocation-table"
                caption="Where your money is"
                rowKey={(r) => r.key}
                rows={rows}
                columns={[
                  { key: "name", header: "Type", render: (r) => <span className="inline-flex items-center gap-2"><Swatch color={r.color} />{r.name}</span> },
                  { key: "share", header: "Share", align: "right", render: (r) => (r.loan ? "" : pctShare(r.value / owned)) },
                  { key: "value", header: "Value", align: "right", render: (r) => money(r.value, data.basis) },
                ]}
              />
              <p className="mt-3 text-[13px] text-muted">{t("Shares are of everything you own, before loans.")}</p>
            </>
          );
        }}
      </Async>
    </Card>
  );
}
