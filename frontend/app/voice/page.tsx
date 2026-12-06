"use client";

import { useCallback, useState } from "react";
import { AppHeader } from "@/components/AppHeader";
import { MyLeave } from "@/components/HrLists";
import { VoicePanel } from "@/components/VoicePanel";
import { useSession } from "@/lib/useSession";

export default function EmployeeVoicePage() {
  const { user, loading } = useSession();
  const [tick, setTick] = useState(0);
  const bump = useCallback(() => setTick((t) => t + 1), []);

  return (
    <>
      <AppHeader user={user} subtitle="Employee" />
      <main className="mx-auto max-w-6xl px-4 py-6">
        {loading || !user ? (
          <p className="py-20 text-center text-gunmetal-300">Loading…</p>
        ) : (
          <div className="grid gap-4 lg:grid-cols-[minmax(0,2fr)_minmax(0,1fr)]">
            <VoicePanel
              hint={`Namaste ${user.first_name}. Try: "Naaku repu casual leave kavali", "Mujhe kitni leave bachi hai?", "Check me in".`}
              onHrEvent={bump}
              preferredLanguage={user.preferred_language}
            />
            <MyLeave refreshKey={tick} />
          </div>
        )}
      </main>
    </>
  );
}
