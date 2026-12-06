"use client";

import { useRouter } from "next/navigation";
import { useEffect, useState } from "react";
import { api, type Slot, type UserInfo } from "./api";

/** Loads the current user for a slot; redirects to login when there is no session. */
export function useSession(slot?: Slot, opts: { redirect?: boolean; requireManager?: boolean } = {}) {
  const router = useRouter();
  const [user, setUser] = useState<UserInfo | null>(null);
  const [loading, setLoading] = useState(true);
  const { redirect = true, requireManager = false } = opts;

  useEffect(() => {
    let alive = true;
    api
      .me(slot)
      .then((u) => {
        if (!alive) return;
        if (requireManager && !u.is_manager) router.replace("/voice");
        setUser(u);
      })
      .catch(() => {
        if (alive && redirect) router.replace("/");
      })
      .finally(() => alive && setLoading(false));
    return () => {
      alive = false;
    };
  }, [slot, redirect, requireManager, router]);

  return { user, setUser, loading };
}
