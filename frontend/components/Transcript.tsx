"use client";

import { useEffect, useRef } from "react";
import type { Message } from "@/lib/store";
import { hasTelugu, romaniseReply } from "@/lib/translit";

export function Transcript({
  messages,
  emptyHint,
  compact = false,
}: {
  messages: Message[];
  emptyHint: string;
  compact?: boolean;
}) {
  const box = useRef<HTMLDivElement>(null);
  const stick = useRef(true);
  useEffect(() => {
    const el = box.current;
    if (el && stick.current) el.scrollTo({ top: el.scrollHeight, behavior: "smooth" });
  }, [messages]);

  // Show the assistant's Telugu in Latin letters when the user is writing Telugu in Latin letters (Tenglish).
  const lastUser = [...messages].reverse().find((m) => m.role === "user" && m.text.trim());
  const romanise = !!lastUser && !hasTelugu(lastUser.text);
  const shown = (m: Message) => (romanise && m.role !== "user" && hasTelugu(m.text) ? romaniseReply(m.text) : m.text);

  return (
    <div className="card flex min-h-[220px] flex-col">
      <div className="flex items-center justify-between border-b border-gunmetal-100/70 px-4 py-2.5">
        <h3 className="card-title">Conversation</h3>
        <span className="text-[11px] text-gunmetal-300">live transcript</span>
      </div>
      <div
        ref={box}
        onScroll={(e) => {
          const el = e.currentTarget;
          stick.current = el.scrollHeight - el.scrollTop - el.clientHeight < 60;
        }}
        className={`flex ${compact ? "max-h-[240px]" : "max-h-[340px]"} flex-1 flex-col gap-2 overflow-y-auto px-4 py-3`}
        role="log"
        aria-live="polite"
      >
        {messages.length === 0 && <p className="m-auto max-w-xs text-center text-sm text-gunmetal-300">{emptyHint}</p>}
        {messages.map((m) => (
          <div key={m.id} className={`flex ${m.role === "user" ? "justify-end" : "justify-start"}`}>
            <div
              className={`max-w-[85%] rounded-2xl px-3.5 py-2 text-[15px] leading-snug ${
                m.role === "user"
                  ? "rounded-br-md bg-teal text-white"
                  : "rounded-bl-md border border-gunmetal-100 bg-white text-gunmetal"
              } ${m.open ? "opacity-90" : ""}`}
            >
              {shown(m) || "…"}
            </div>
          </div>
        ))}
      </div>
    </div>
  );
}
