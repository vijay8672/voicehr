"use client";

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { useStore } from "zustand";
import { getConfig, type Slot } from "@/lib/api";
import { createVoiceStore } from "@/lib/store";
import { VoiceClient } from "@/lib/ws";
import { ActionTimeline } from "./ActionTimeline";
import { LanguageBadge, LatencyBadge, StatusPill } from "./Badges";
import { ConfirmationCard } from "./ConfirmationCard";
import { MuteIcon, SendIcon } from "./icons";
import { MicButton } from "./MicButton";
import { noticeSeen, PrivacyNotice } from "./PrivacyNotice";
import { Transcript } from "./Transcript";
import { Waveform } from "./Waveform";

export interface VoicePanelHandle {
  hrEventTick: number;
}

export function VoicePanel({
  slot,
  hint,
  compact = false,
  onHrEvent,
  preferredLanguage,
}: {
  slot?: Slot;
  hint: string;
  compact?: boolean;
  onHrEvent?: () => void;
  preferredLanguage?: string | null;
}) {
  const store = useMemo(() => createVoiceStore(), []);
  const client = useRef<VoiceClient | null>(null);
  if (!client.current && typeof window !== "undefined") client.current = new VoiceClient(store, slot);

  const status = useStore(store, (s) => s.status);
  const messages = useStore(store, (s) => s.messages);
  const timeline = useStore(store, (s) => s.timeline);
  const confirmation = useStore(store, (s) => s.confirmation);
  const lang = useStore(store, (s) => s.lang);
  const latency = useStore(store, (s) => s.latency);
  const heard = useStore(store, (s) => s.heard);
  const error = useStore(store, (s) => s.error);
  const muted = useStore(store, (s) => s.muted);
  const tick = useStore(store, (s) => s.hrEventTick);
  const [text, setText] = useState("");
  const [noticeVersion, setNoticeVersion] = useState<string | undefined>();
  const [showNotice, setShowNotice] = useState(false);
  useEffect(() => {
    getConfig().then((c) => setNoticeVersion(c.privacy?.notice_version), () => undefined);
  }, []);
  // The notice is shown before the microphone opens for the first time, and again whenever it changes.
  // Fail safe: if the version is not known (config still loading or unreachable), show it anyway.
  const start = async () => {
    let version = noticeVersion;
    if (version === undefined) {
      try {
        version = (await getConfig()).privacy?.notice_version;
      } catch {
        version = undefined;
      }
    }
    if (!version || !noticeSeen(version)) setShowNotice(true);
    else void client.current?.start();
  };

  useEffect(() => {
    if (tick) onHrEvent?.();
  }, [tick, onHrEvent]);
  useEffect(() => () => void client.current?.stop(), []);

  const getAnalysers = useCallback(() => client.current?.analysers ?? { mic: null, out: null }, []);
  const live = !["idle", "ended", "error"].includes(status);

  return (
    <div className={`grid gap-4 ${compact ? "" : "lg:grid-cols-[minmax(0,1fr)_minmax(0,1fr)]"}`}>
      <div className="flex flex-col gap-4">
        <div className="card flex flex-col items-center gap-4 px-5 pb-5 pt-6">
          <div className="flex w-full flex-wrap items-center justify-between gap-2">
            <StatusPill status={status} />
            <div className="flex flex-wrap items-center gap-2">
              <LanguageBadge lang={lang} />
              <LatencyBadge server={latency} heard={heard} />
            </div>
          </div>
          <MicButton
            status={status}
            size={compact ? "md" : "lg"}
            onStart={() => void start()}
            onStop={() => void client.current?.stop()}
          />
          <Waveform getAnalysers={getAnalysers} active={live} speaking={status === "speaking"} />
          {error && (
            <p role="alert" className="w-full rounded-xl border border-rose-soft/30 bg-rose-50 px-3 py-2 text-sm text-rose-soft">
              {error}
            </p>
          )}
          <div className="flex w-full items-center gap-2">
            <button
              type="button"
              className={`btn-ghost px-3 ${muted ? "border-rose-soft/40 text-rose-soft" : ""}`}
              disabled={!live}
              onClick={() => client.current?.setMuted(!muted)}
              aria-pressed={muted}
              title={muted ? "Unmute microphone" : "Mute microphone"}
            >
              <MuteIcon />
            </button>
            <form
              className="flex flex-1 gap-2"
              onSubmit={(e) => {
                e.preventDefault();
                if (text.trim()) {
                  client.current?.sendText(text.trim());
                  setText("");
                }
              }}
            >
              <input
                className="input"
                placeholder={live ? "Or type here (too noisy?)" : "Start voice first"}
                value={text}
                onChange={(e) => setText(e.target.value)}
                disabled={!live}
                maxLength={500}
                aria-label="Type a message"
              />
              <button type="submit" className="btn-ghost px-3" disabled={!live || !text.trim()} aria-label="Send">
                <SendIcon />
              </button>
            </form>
          </div>
        </div>
        <ConfirmationCard
          c={confirmation}
          onConfirm={() => client.current?.confirm("confirm")}
          onCancel={() => client.current?.confirm("cancel")}
        />
        <Transcript messages={messages} emptyHint={hint} compact={compact} />
      </div>
      <ActionTimeline steps={timeline} compact={compact} />
      {showNotice && (
        <PrivacyNotice
          preferredLanguage={preferredLanguage}
          onClose={() => setShowNotice(false)}
          onAccept={() => {
            setShowNotice(false);
            void client.current?.start();
          }}
        />
      )}
    </div>
  );
}
