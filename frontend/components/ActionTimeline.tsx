"use client";

import { useEffect, useRef } from "react";
import type { TimelineStep } from "@/lib/store";

const KIND_LABEL: Record<string, string> = {
  heard: "Heard",
  intent: "Understood",
  tool: "Tool",
  confirmation: "Confirm",
  hrms_write: "HRMS write",
  notification: "Notified",
  escalation: "Escalated",
  system: "System",
  error: "Error",
};

const DOT: Record<TimelineStep["status"], string> = {
  running: "bg-amber-soft animate-pulse",
  ok: "bg-teal",
  waiting: "bg-amber-soft",
  error: "bg-rose-soft",
  cancelled: "bg-gunmetal-300",
};

export function ActionTimeline({ steps, compact = false }: { steps: TimelineStep[]; compact?: boolean }) {
  const shown = steps.filter((s) => !(s.kind === "heard" && s.title === "Heard user")).slice(-30);
  const list = useRef<HTMLOListElement>(null);
  useEffect(() => {
    list.current?.scrollTo({ top: list.current.scrollHeight, behavior: "smooth" });
  }, [steps]);
  return (
    <div className="card flex flex-col">
      <div className="flex items-center justify-between border-b border-gunmetal-100/70 px-4 py-2.5">
        <h3 className="card-title">Action timeline</h3>
        <span className="text-[11px] text-gunmetal-300">heard → tools → confirm → HRMS</span>
      </div>
      <ol ref={list} className={`${compact ? "max-h-[260px]" : "max-h-[70vh]"} space-y-0 overflow-y-auto px-4 py-3`} aria-label="Action timeline">
        {shown.length === 0 && <li className="py-6 text-center text-sm text-gunmetal-300">Steps appear here as the agent works.</li>}
        {shown.map((s, i) => (
          <li key={s.id} className="relative flex gap-3 pb-3">
            {i < shown.length - 1 && <span className="absolute left-[5px] top-4 h-full w-px bg-gunmetal-100" aria-hidden />}
            <span className={`mt-1.5 h-[11px] w-[11px] shrink-0 rounded-full ${DOT[s.status]}`} aria-hidden />
            <div className="min-w-0 flex-1">
              <div className="flex items-baseline gap-2">
                <span className="text-[11px] font-semibold text-gunmetal-300">{KIND_LABEL[s.kind] ?? s.kind}</span>
                <span className="truncate text-sm font-medium text-gunmetal">{s.title}</span>
                {typeof s.ms === "number" && (
                  <span className="ml-auto shrink-0 font-mono text-[11px] text-gunmetal-500">{Math.round(s.ms)} ms</span>
                )}
              </div>
              {s.detail && <p className="mt-0.5 line-clamp-2 text-xs text-gunmetal-500">{s.detail}</p>}
            </div>
          </li>
        ))}
      </ol>
    </div>
  );
}
