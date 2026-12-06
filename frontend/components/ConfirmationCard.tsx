"use client";

import { useEffect, useState } from "react";
import type { ConfirmationState } from "@/lib/store";
import { CheckIcon, XIcon } from "./icons";

/** Visible during the read-back. Saying "yes" works, and so does tapping Confirm (it is sent as a user turn). */
export function ConfirmationCard({
  c,
  onConfirm,
  onCancel,
}: {
  c: ConfirmationState | null;
  onConfirm: () => void;
  onCancel: () => void;
}) {
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    if (c?.state !== "awaiting") return;
    const t = setInterval(() => setNow(Date.now()), 500);
    return () => clearInterval(t);
  }, [c?.state]);

  if (!c || c.state === "closed") return null;
  const left = c.expires_at ? Math.max(0, Math.round((c.expires_at - now) / 1000)) : null;
  const tone =
    c.state === "done" ? "border-teal/40" : c.state === "failed" ? "border-rose-soft/40" : "border-amber-soft/40";

  return (
    <section className={`card border-2 ${tone} p-4`} aria-live="assertive" aria-label="Confirmation">
      <div className="mb-2 flex items-center justify-between">
        <h3 className="text-sm font-semibold text-gunmetal">{c.card?.title ?? "Confirm action"}</h3>
        <span className="text-xs text-gunmetal-500">
          {c.state === "awaiting" && (left != null ? `Say "yes" or "no" · ${left}s` : `Say "yes" or "no"`)}
          {c.state === "executing" && "Submitting to HRMS…"}
          {c.state === "done" && "Done"}
          {c.state === "failed" && "Not submitted"}
        </span>
      </div>
      {c.card?.rows && (
        <dl className="grid grid-cols-[auto,1fr] gap-x-4 gap-y-1 text-sm">
          {c.card.rows.map(([k, v]) => (
            <div key={k} className="contents">
              <dt className="text-gunmetal-500">{k}</dt>
              <dd className="font-medium text-gunmetal">{v}</dd>
            </div>
          ))}
        </dl>
      )}
      {c.state === "failed" && c.message && <p className="mt-2 text-sm text-rose-soft">{c.message}</p>}
      {c.state === "awaiting" && (
        <div className="mt-3 flex gap-2">
          <button type="button" className="btn-primary flex-1" onClick={onConfirm}>
            <CheckIcon /> Confirm
          </button>
          <button type="button" className="btn-ghost flex-1" onClick={onCancel}>
            <XIcon /> Cancel
          </button>
        </div>
      )}
    </section>
  );
}
