"use client";

import { useCallback, useEffect, useState } from "react";
import { api, fmtRange, type BalanceItem, type LeaveItem, type Slot } from "@/lib/api";

function usePoll<T>(fn: () => Promise<T>, deps: unknown[], everyMs = 5000): [T | null, () => void, string | null] {
  const [data, setData] = useState<T | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const load = useCallback(() => {
    fn().then(
      (d) => {
        setData(d);
        setErr(null);
      },
      (e: Error) => setErr(e.message),
    );
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, deps);
  useEffect(() => {
    load();
    const t = setInterval(load, everyMs);
    return () => clearInterval(t);
  }, [load, everyMs]);
  return [data, load, err];
}

const STATUS_TONE: Record<string, string> = {
  PENDING: "border-amber-soft/30 bg-amber-50 text-amber-soft",
  APPROVED: "border-teal/30 bg-teal-50 text-teal-800",
  REJECTED: "border-rose-soft/30 bg-rose-50 text-rose-soft",
  CANCELLED: "border-gunmetal-100 bg-white text-gunmetal-500",
};

export function ApprovalsList({ slot, refreshKey }: { slot?: Slot; refreshKey: number }) {
  const [data, reload, err] = usePoll(() => api.approvals(slot), [slot], 4000);
  useEffect(() => reload(), [refreshKey, reload]);
  const items = data?.items ?? [];
  return (
    <div className="card">
      <div className="flex items-center justify-between border-b border-gunmetal-100/70 px-4 py-2.5">
        <h3 className="card-title">Pending approvals</h3>
        <span className="chip border-gunmetal-100 bg-white/70 text-gunmetal">{items.length}</span>
      </div>
      <ul className="divide-y divide-gunmetal-100/70">
        {err && <li className="px-4 py-3 text-sm text-rose-soft">{err}</li>}
        {!err && items.length === 0 && <li className="px-4 py-5 text-center text-sm text-gunmetal-300">Nothing waiting. All caught up.</li>}
        {items.map((r) => (
          <li key={r.id} className="flex items-center gap-3 px-4 py-2.5">
            <div className="grid h-9 w-9 shrink-0 place-items-center rounded-full bg-teal-50 text-sm font-semibold text-teal-800" aria-hidden>
              {(r.employee_name ?? "?").split(" ").map((p) => p[0]).join("").slice(0, 2)}
            </div>
            <div className="min-w-0 flex-1">
              <p className="truncate text-sm font-semibold text-gunmetal">{r.employee_name}</p>
              <p className="truncate text-xs text-gunmetal-500">
                {r.leave_type_name} · {fmtRange(r.start_date, r.end_date)}
                {r.days ? ` · ${r.days} d` : ""}
                {r.reason ? ` · ${r.reason}` : ""}
              </p>
            </div>
            <span className="font-mono text-[11px] text-gunmetal-300">{r.id}</span>
          </li>
        ))}
      </ul>
    </div>
  );
}

export function MyLeave({ slot, refreshKey }: { slot?: Slot; refreshKey: number }) {
  const [bal, reloadB] = usePoll(() => api.balances(slot), [slot], 8000);
  const [reqs, reloadR] = usePoll(() => api.myRequests(slot), [slot], 4000);
  useEffect(() => {
    reloadB();
    reloadR();
  }, [refreshKey, reloadB, reloadR]);
  return (
    <div className="card">
      <div className="border-b border-gunmetal-100/70 px-4 py-2.5">
        <h3 className="card-title">My leave</h3>
      </div>
      <div className="grid grid-cols-3 gap-2 px-4 py-3">
        {(bal?.items ?? []).map((b: BalanceItem) => (
          <div key={b.leave_type_name} className={`rounded-xl border px-3 py-2 ${b.eligible ? "border-gunmetal-100 bg-white/70" : "border-dashed border-gunmetal-100 opacity-60"}`}>
            <p className="text-[11px] font-medium text-gunmetal-500">{b.leave_type_name}</p>
            <p className="font-mono text-lg font-semibold text-gunmetal">{b.eligible ? b.available : "—"}</p>
            {b.pending > 0 && <p className="text-[11px] text-amber-soft">{b.pending} pending</p>}
          </div>
        ))}
      </div>
      <ul className="divide-y divide-gunmetal-100/70 border-t border-gunmetal-100/70">
        {(reqs?.items ?? []).slice(0, 5).map((r: LeaveItem) => (
          <li key={r.id} className="flex items-center gap-2 px-4 py-2 text-sm">
            <span className="flex-1 truncate text-gunmetal">
              {r.leave_type_name} · {fmtRange(r.start_date, r.end_date)}
            </span>
            <span className={`chip ${STATUS_TONE[r.status] ?? STATUS_TONE.CANCELLED}`}>{r.status.toLowerCase()}</span>
          </li>
        ))}
        {reqs && reqs.items.length === 0 && <li className="px-4 py-3 text-center text-sm text-gunmetal-300">No leave requests yet.</li>}
      </ul>
    </div>
  );
}
