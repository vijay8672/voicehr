"use client";

import type { VoiceStatus } from "@/lib/store";
import { MicIcon, StopIcon } from "./icons";

const LABEL: Record<VoiceStatus, string> = {
  idle: "Tap to talk",
  connecting: "Connecting…",
  listening: "Listening",
  thinking: "Checking HR…",
  speaking: "Speaking (talk to interrupt)",
  reconnecting: "Reconnecting…",
  ended: "Tap to talk again",
  error: "Tap to retry",
};

export function MicButton({
  status,
  onStart,
  onStop,
  size = "lg",
}: {
  status: VoiceStatus;
  onStart: () => void;
  onStop: () => void;
  size?: "lg" | "md";
}) {
  const live = !["idle", "ended", "error"].includes(status);
  const dim = size === "lg" ? "h-28 w-28" : "h-20 w-20";
  const ring =
    status === "speaking" ? "ring-gunmetal/20" : status === "thinking" ? "ring-amber-soft/30" : live ? "ring-teal/25" : "ring-transparent";
  return (
    <div className="flex flex-col items-center gap-3">
      <button
        type="button"
        onClick={live ? onStop : onStart}
        aria-pressed={live}
        aria-label={live ? "Stop voice session" : "Start voice session"}
        className={`${dim} relative grid place-items-center rounded-full text-white shadow-lg ring-[10px] transition-all duration-300 focus-visible:outline focus-visible:outline-4 focus-visible:outline-offset-4 focus-visible:outline-teal ${ring} ${
          live ? "bg-gunmetal hover:bg-gunmetal/90" : "bg-teal hover:bg-teal-700"
        }`}
      >
        {live ? <StopIcon className={size === "lg" ? "h-9 w-9" : "h-7 w-7"} /> : <MicIcon className={size === "lg" ? "h-11 w-11" : "h-8 w-8"} />}
      </button>
      <p className="text-sm font-medium text-gunmetal-500" aria-live="polite">
        {LABEL[status]}
      </p>
    </div>
  );
}
