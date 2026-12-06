"use client";

import Link from "next/link";
import { useRouter } from "next/navigation";
import { useEffect, useState } from "react";
import { AppHeader } from "@/components/AppHeader";
import { api, type MockUser, type PublicConfig, type UserInfo } from "@/lib/api";

const LANG_NAME: Record<string, string> = { "te-IN": "Telugu", "hi-IN": "Hindi", "en-IN": "English" };

export default function LoginPage() {
  const router = useRouter();
  const [cfg, setCfg] = useState<PublicConfig | null>(null);
  const [mockUsers, setMockUsers] = useState<MockUser[]>([]);
  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");
  const [busy, setBusy] = useState<string | null>(null);
  const [err, setErr] = useState<string | null>(null);

  useEffect(() => {
    api.config().then((c) => {
      setCfg(c);
      if (c.mock_hrms) api.mockUsers().then(setMockUsers).catch(() => undefined);
    }, () => setErr("Backend is not reachable"));
  }, []);

  const go = (u: UserInfo) => router.push(u.is_manager ? "/manager" : "/voice");

  async function submit(e: React.FormEvent) {
    e.preventDefault();
    setBusy("form");
    setErr(null);
    try {
      go(await api.login(username, password));
    } catch (ex) {
      setErr(ex instanceof Error ? ex.message : "Login failed");
    } finally {
      setBusy(null);
    }
  }

  async function pick(u: MockUser) {
    setBusy(u.username);
    setErr(null);
    try {
      go(await api.mockLogin(u.username));
    } catch (ex) {
      setErr(ex instanceof Error ? ex.message : "Login failed");
    } finally {
      setBusy(null);
    }
  }

  return (
    <>
      <AppHeader />
      <main className="mx-auto grid max-w-6xl gap-8 px-4 py-10 lg:grid-cols-[1.1fr_1fr] lg:py-16">
        <section className="flex flex-col justify-center">
          <h1 className="text-4xl font-semibold leading-tight tracking-tight text-gunmetal sm:text-5xl">
            HR by voice, <span className="text-teal">in your language</span>.
          </h1>
          <p className="mt-4 max-w-lg text-lg text-gunmetal-500">
            Check in, apply for leave, ask about policy, approve your team&apos;s requests. Speak in Telugu, Hindi, English, or a
            mix of them. VoiceHR reads every action back to you and acts only after you say yes.
          </p>
          <ul className="mt-6 space-y-2 text-sm text-gunmetal">
            <li>
              <span className="font-semibold text-teal">&ldquo;Naaku repu casual leave kavali&rdquo;</span> → validated, read back, filed in HRMS
            </li>
            <li>
              <span className="font-semibold text-teal">&ldquo;Priya ki leave approve karo&rdquo;</span> → manager approves by voice
            </li>
          </ul>
          {cfg && (
            <p className="mt-8 text-xs text-gunmetal-300">
              {cfg.model} · Vertex AI {cfg.region} · grounding: {cfg.grounding.replaceAll("_", " ")}
              {cfg.mock_hrms ? " · demo HRMS" : ""}
            </p>
          )}
        </section>

        <section className="card p-6">
          <h2 className="text-lg font-semibold text-gunmetal">Sign in with your HRMS account</h2>
          <form onSubmit={submit} className="mt-4 space-y-3">
            <label className="block text-sm text-gunmetal-500">
              Email or employee ID
              <input className="input mt-1" autoComplete="username" value={username} onChange={(e) => setUsername(e.target.value)} required />
            </label>
            <label className="block text-sm text-gunmetal-500">
              Password
              <input className="input mt-1" type="password" autoComplete="current-password" value={password} onChange={(e) => setPassword(e.target.value)} required />
            </label>
            <button className="btn-primary w-full py-2.5" disabled={busy !== null}>
              {busy === "form" ? "Signing in…" : "Sign in"}
            </button>
          </form>
          {err && (
            <p role="alert" className="mt-3 rounded-xl border border-rose-soft/30 bg-rose-50 px-3 py-2 text-sm text-rose-soft">
              {err}
            </p>
          )}

          {cfg?.mock_hrms && mockUsers.length > 0 && (
            <div className="mt-6 border-t border-gunmetal-100/70 pt-5">
              <p className="text-sm font-semibold text-gunmetal">Demo users</p>
              <p className="text-xs text-gunmetal-500">Seeded demo HRMS. No real employee data.</p>
              <div className="mt-3 grid grid-cols-2 gap-2">
                {mockUsers.map((u) => (
                  <button
                    key={u.username}
                    type="button"
                    onClick={() => pick(u)}
                    disabled={busy !== null}
                    className="rounded-xl border border-gunmetal-100 bg-white/70 px-3 py-2.5 text-left transition hover:border-teal/40 hover:bg-white"
                  >
                    <span className="block text-sm font-semibold text-gunmetal">{u.name}</span>
                    <span className="block text-xs text-gunmetal-500">
                      {u.role} · {LANG_NAME[u.language] ?? u.language}
                    </span>
                  </button>
                ))}
              </div>
              <Link href="/demo" className="btn-ghost mt-3 w-full">
                Open split-screen demo (employee + manager)
              </Link>
            </div>
          )}
        </section>
      </main>
    </>
  );
}
