"use client";

import Link from "next/link";
import { useRouter } from "next/navigation";
import { api, type UserInfo } from "@/lib/api";
import { LogoMark } from "./icons";

export function AppHeader({ user, subtitle }: { user?: UserInfo | null; subtitle?: string }) {
  const router = useRouter();
  return (
    <header className="sticky top-0 z-10 border-b border-white/60 bg-ivory/80 backdrop-blur-md">
      <div className="mx-auto flex max-w-6xl items-center gap-3 px-4 py-3">
        <Link href="/" className="flex items-center gap-2.5" aria-label="Ziantrix VoiceHR home">
          <LogoMark />
          <span className="text-[15px] font-semibold tracking-tight text-gunmetal">
            Ziantrix <span className="text-teal">VoiceHR</span>
          </span>
        </Link>
        {subtitle && <span className="hidden text-sm text-gunmetal-500 sm:inline">· {subtitle}</span>}
        <div className="ml-auto flex items-center gap-3">
          <Link href="/privacy" className="text-sm text-gunmetal-500 hover:text-teal">
            Privacy
          </Link>
          {user && (
            <>
              <span className="hidden text-sm text-gunmetal sm:inline">
                {user.name} <span className="text-gunmetal-300">({user.is_manager ? "manager" : "employee"})</span>
              </span>
              <button
                type="button"
                className="btn-ghost py-1.5"
                onClick={async () => {
                  await api.logout().catch(() => undefined);
                  router.push("/");
                }}
              >
                Log out
              </button>
            </>
          )}
        </div>
      </div>
    </header>
  );
}
