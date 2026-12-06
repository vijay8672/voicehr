"use client";

import { useCallback, useEffect, useState } from "react";
import { AppHeader } from "@/components/AppHeader";
import { ApprovalsList, MyLeave } from "@/components/HrLists";
import { VoicePanel } from "@/components/VoicePanel";
import { api, type MetricsSummary, type MockUser, type PublicConfig, type Slot, type UserInfo } from "@/lib/api";

/** Split screen: employee | manager. Each side holds its own session (cookie slot), so one recording shows the whole loop. */
function SideLogin({ slot, role, onReady }: { slot: Slot; role: "employee" | "manager"; onReady: (u: UserInfo) => void }) {
  const [cfg, setCfg] = useState<PublicConfig | null>(null);
  const [users, setUsers] = useState<MockUser[]>([]);
  const [u, setU] = useState("");
  const [p, setP] = useState("");
  const [err, setErr] = useState<string | null>(null);

  useEffect(() => {
    api.me(slot).then(onReady, () =>
      api.config().then((c) => {
        setCfg(c);
        if (c.mock_hrms) api.mockUsers().then(setUsers).catch(() => undefined);
      }),
    );
  }, [slot, onReady]);

  const options = users.filter((x) => (role === "manager" ? x.role === "manager" : x.role !== "manager"));
  return (
    <div className="card p-5">
      <p className="text-sm font-semibold text-gunmetal">Sign in as {role}</p>
      {cfg?.mock_hrms ? (
        <div className="mt-3 flex flex-wrap gap-2">
          {options.map((x) => (
            <button key={x.username} className="btn-ghost" onClick={() => api.mockLogin(x.username, slot).then(onReady, (e: Error) => setErr(e.message))}>
              {x.name}
            </button>
          ))}
        </div>
      ) : (
        <form
          className="mt-3 space-y-2"
          onSubmit={(e) => {
            e.preventDefault();
            api.login(u, p, slot).then(onReady, (ex: Error) => setErr(ex.message));
          }}
        >
          <input className="input" placeholder="Email or employee ID" value={u} onChange={(e) => setU(e.target.value)} autoComplete="off" />
          <input className="input" type="password" placeholder="Password" value={p} onChange={(e) => setP(e.target.value)} autoComplete="off" />
          <button className="btn-primary w-full">Sign in</button>
        </form>
      )}
      {err && <p className="mt-2 text-sm text-rose-soft">{err}</p>}
    </div>
  );
}

function MetricsBar() {
  const [m, setM] = useState<MetricsSummary | null>(null);
  useEffect(() => {
    const load = () =>
      api
        .metrics("mgr")
        .catch(() => api.metrics("emp"))
        .then(setM)
        .catch(() => undefined);
    load();
    const t = setInterval(load, 3000);
    return () => clearInterval(t);
  }, []);
  const cells: [string, string][] = [
    ["Time to first audio p50", m?.ttfa_ms_p50 != null ? `${Math.round(m.ttfa_ms_p50)} ms` : "—"],
    ["p95", m?.ttfa_ms_p95 != null ? `${Math.round(m.ttfa_ms_p95)} ms` : "—"],
    ["Heard by user p50", m?.client_ttfa_ms_p50 != null ? `${Math.round(m.client_ttfa_ms_p50)} ms` : "—"],
    ["HRMS writes", String(m?.successful_writes ?? 0)],
    ["Tool calls", String(m?.tool_calls ?? 0)],
    ["Clarifications", String(m?.clarifications ?? 0)],
    ["Out of policy", String(m?.out_of_policy ?? 0)],
    ["Escalations", String(m?.escalations ?? 0)],
    ["Barge-ins", String(m?.interruptions ?? 0)],
  ];
  return (
    <div className="card grid grid-cols-2 gap-px overflow-hidden sm:grid-cols-3 lg:grid-cols-9">
      {cells.map(([k, v]) => (
        <div key={k} className="px-4 py-3">
          <p className="text-[11px] text-gunmetal-500">{k}</p>
          <p className="font-mono text-lg font-semibold text-gunmetal">{v}</p>
        </div>
      ))}
    </div>
  );
}

export default function DemoPage() {
  const [emp, setEmp] = useState<UserInfo | null>(null);
  const [mgr, setMgr] = useState<UserInfo | null>(null);
  const [tick, setTick] = useState(0);
  const bump = useCallback(() => setTick((t) => t + 1), []);
  const onEmp = useCallback((u: UserInfo) => setEmp(u), []);
  const onMgr = useCallback((u: UserInfo) => setMgr(u), []);
  const [resetMsg, setResetMsg] = useState<string | null>(null);
  const reset = async () => {
    if (!window.confirm("Reset the demo data? Leave requests go back to the starting state and the metrics bar clears.")) return;
    try {
      await api.demoReset(mgr ? "mgr" : "emp");
      setResetMsg("Demo data reset.");
      bump();
    } catch {
      setResetMsg("Reset failed. Sign in on one side first.");
    }
    setTimeout(() => setResetMsg(null), 4000);
  };

  return (
    <>
      <AppHeader subtitle="Live demo: employee and manager, human in the loop" />
      <main className="mx-auto max-w-[1500px] space-y-4 px-4 py-5">
        <MetricsBar />
        {(emp || mgr) && (
          <div className="flex items-center justify-end gap-3">
            {resetMsg && <span role="status" className="text-sm text-gunmetal-500">{resetMsg}</span>}
            <button type="button" className="btn-ghost py-1 text-sm" onClick={() => void reset()}>
              Reset demo data
            </button>
          </div>
        )}
        <div className="grid gap-4 xl:grid-cols-2">
          <section aria-label="Employee" className="space-y-3">
            <div className="flex items-baseline gap-2">
              <h2 className="text-lg font-semibold text-gunmetal">Employee</h2>
              <span className="text-sm text-gunmetal-500">{emp ? `${emp.name}, shop floor` : ""}</span>
            </div>
            {emp ? (
              <>
                <VoicePanel slot="emp" compact hint={`Try: "Naaku repu casual leave kavali"`} onHrEvent={bump} />
                <MyLeave slot="emp" refreshKey={tick} />
              </>
            ) : (
              <SideLogin slot="emp" role="employee" onReady={onEmp} />
            )}
          </section>
          <section aria-label="Manager" className="space-y-3">
            <div className="flex items-baseline gap-2">
              <h2 className="text-lg font-semibold text-gunmetal">Manager</h2>
              <span className="text-sm text-gunmetal-500">{mgr ? `${mgr.name}, approver` : ""}</span>
            </div>
            {mgr ? (
              <>
                <ApprovalsList slot="mgr" refreshKey={tick} />
                <VoicePanel slot="mgr" compact hint={`Try: "Priya ki leave approve karo"`} onHrEvent={bump} />
              </>
            ) : (
              <SideLogin slot="mgr" role="manager" onReady={onMgr} />
            )}
          </section>
        </div>
      </main>
    </>
  );
}
