"use client";

import { useCallback, useState } from "react";
import { AppHeader } from "@/components/AppHeader";
import { ApprovalsList } from "@/components/HrLists";
import { VoicePanel } from "@/components/VoicePanel";
import { useSession } from "@/lib/useSession";

export default function ManagerPage() {
  const { user, loading } = useSession(undefined, { requireManager: true });
  const [tick, setTick] = useState(0);
  const bump = useCallback(() => setTick((t) => t + 1), []);

  return (
    <>
      <AppHeader user={user} subtitle="Manager" />
      <main className="mx-auto max-w-6xl px-4 py-6">
        {loading || !user ? (
          <p className="py-20 text-center text-gunmetal-300">Loading…</p>
        ) : (
          <div className="grid gap-4 lg:grid-cols-[minmax(0,2fr)_minmax(0,1fr)]">
            <VoicePanel
              hint={`Try: "Pending approvals enti?", "Suresh ki leave approve karo", "Ravi leave reject cheyyi, reason: shutdown week".`}
              onHrEvent={bump}
              preferredLanguage={user.preferred_language}
            />
            <ApprovalsList refreshKey={tick} />
          </div>
        )}
      </main>
    </>
  );
}
