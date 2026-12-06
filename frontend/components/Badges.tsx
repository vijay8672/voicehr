"use client";

import { percentile } from "@/lib/store";

type Series = { last: number | null; history: number[] };

/**
 * What the user waited: end of their speech → answer audible on this device (measured in the browser).
 * Until a browser measurement exists (e.g. no mic), it shows the server's time to first audio instead.
 */
export function LatencyBadge({ server, heard }: { server: Series; heard: Series }) {
  const useHeard = heard.last != null;
  const { last, history } = useHeard ? heard : server;
  const p50 = percentile(history, 50);
  const tone =
    last == null ? "border-gunmetal-100 text-gunmetal-300" : last < 1000 ? "border-teal/30 bg-teal-50 text-teal-800" : last < 1600 ? "border-amber-soft/30 bg-amber-50 text-amber-soft" : "border-rose-soft/30 bg-rose-50 text-rose-soft";
  const title = useHeard
    ? `End of your speech → answer audible on this device${server.last != null ? ` (server: first audio after ${server.last} ms)` : ""}`
    : "End of your speech → first audio from the agent (server-side)";
  return (
    <span className={`chip ${tone}`} title={title}>
      <span className="font-mono">{last == null ? "—" : `${last} ms`}</span>
      <span className="opacity-70">
        {useHeard ? "until you heard it" : "to first audio"}
        {p50 != null && history.length > 1 ? ` · p50 ${p50}` : ""}
      </span>
    </span>
  );
}

export function LanguageBadge({ lang }: { lang: { code: string; label: string } | null }) {
  return (
    <span className="chip border-gunmetal-100 bg-white/70 text-gunmetal" title="Detected language of your last turn">
      <span className="h-1.5 w-1.5 rounded-full bg-teal" aria-hidden />
      {lang?.label && lang.label !== "-" ? lang.label : "Language: auto"}
    </span>
  );
}

export function StatusPill({ status }: { status: string }) {
  const map: Record<string, string> = {
    listening: "bg-teal-50 text-teal-800 border-teal/20",
    speaking: "bg-gunmetal-100/60 text-gunmetal border-gunmetal-100",
    thinking: "bg-amber-50 text-amber-soft border-amber-soft/20",
    connecting: "bg-white text-gunmetal-500 border-gunmetal-100",
    reconnecting: "bg-amber-50 text-amber-soft border-amber-soft/20",
    error: "bg-rose-50 text-rose-soft border-rose-soft/20",
  };
  return <span className={`chip capitalize ${map[status] ?? "border-gunmetal-100 bg-white/60 text-gunmetal-500"}`}>{status}</span>;
}
