"use client";

import { useEffect, useState } from "react";
import { AppHeader } from "@/components/AppHeader";
import { api, ApiError, getConfig, regionName, type PrivacyInfo } from "@/lib/api";

/** Full privacy notice (DPDP Act s.5 / Rule 3 style, GDPR Arts. 13-14, EU AI Act Art. 50) and self-service rights. */
export default function PrivacyPage() {
  const [info, setInfo] = useState<PrivacyInfo | null>(null);
  const [msg, setMsg] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    getConfig().then((c) => setInfo(c.privacy ?? null), () => setMsg("The service is not reachable right now."));
  }, []);

  const city = regionName(info?.region ?? "asia-south1");

  async function download() {
    setBusy(true);
    setMsg(null);
    try {
      const data = await api.myData();
      const url = URL.createObjectURL(new Blob([JSON.stringify(data, null, 2)], { type: "application/json" }));
      const a = document.createElement("a");
      a.href = url;
      a.download = "voicehr-my-data.json";
      a.click();
      URL.revokeObjectURL(url);
    } catch (e) {
      setMsg(e instanceof ApiError && e.status === 401 ? "Sign in first to download your data." : "Download failed.");
    } finally {
      setBusy(false);
    }
  }

  async function erase() {
    setBusy(true);
    setMsg(null);
    try {
      const r = await api.eraseDetails();
      setMsg(`Done. Readable details removed from ${r.records_cleared} activity record(s).`);
    } catch (e) {
      setMsg(e instanceof ApiError && e.status === 401 ? "Sign in first." : "That did not work. Please try again.");
    } finally {
      setBusy(false);
    }
  }

  return (
    <>
      <AppHeader subtitle="Privacy" />
      <main className="mx-auto max-w-3xl space-y-6 px-4 py-8 text-[15px] leading-relaxed text-gunmetal">
        <section>
          <h1 className="mb-2 text-2xl font-semibold">How VoiceHR uses your data</h1>
          <p>
            VoiceHR is an <strong>AI assistant</strong> that lets you check leave, apply for leave, check in and out,
            and (for managers) approve leave by voice. It works for{" "}
            {info?.controller ? <strong>{info.controller}</strong> : "your employer"}, which decides how your HR data
            is used. Your HR record stays in your company&apos;s HR system; VoiceHR acts there only with your own login.
          </p>
        </section>

        <section>
          <h2 className="mb-2 text-lg font-semibold">What is used, why, and for how long</h2>
          <div className="overflow-x-auto">
            <table className="w-full border-collapse text-left text-sm">
              <thead>
                <tr className="border-b border-gunmetal/10 text-gunmetal-500">
                  <th className="py-2 pr-3 font-medium">Data</th>
                  <th className="py-2 pr-3 font-medium">Why</th>
                  <th className="py-2 font-medium">How long</th>
                </tr>
              </thead>
              <tbody>
                {(info?.inventory ?? []).map((row) => (
                  <tr key={row.data} className="border-b border-gunmetal/5 align-top">
                    <td className="py-2 pr-3 font-medium">{row.data}</td>
                    <td className="py-2 pr-3">{row.use}</td>
                    <td className="py-2">{row.kept}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </section>

        <section>
          <h2 className="mb-2 text-lg font-semibold">What VoiceHR never does</h2>
          <ul className="list-disc space-y-1 pl-5">
            <li>Record or store your voice, or identify you by your voice.</li>
            <li>Guess your mood or emotions from your voice.</li>
            <li>Ask why you are unwell or for other sensitive details. A leave reason is optional.</li>
            <li>Submit anything you have not confirmed. You hear a read-back first, and you can always tap Confirm or Cancel.</li>
            <li>Let Google train its models on your conversations.</li>
          </ul>
        </section>

        <section>
          <h2 className="mb-2 text-lg font-semibold">Automated checks</h2>
          <p>
            Before an HR request is submitted, VoiceHR checks that your reply to &quot;Shall I go ahead?&quot; was a clear
            yes. Fixed word rules decide first, and a &quot;no&quot; always wins. If they cannot tell, a separate AI check
            reads only your reply and a summary of the request, without your name. If it is still unsure, you are simply
            asked again, or you can tap Confirm. The check never approves or rejects leave: your manager does.
          </p>
        </section>

        <section>
          <h2 className="mb-2 text-lg font-semibold">Where it is processed</h2>
          <p>
            On Google Cloud in the {city} region, under Google&apos;s Cloud Data Processing Addendum. Policy search may use
            Google&apos;s global search service; it receives your question, not your name or employee ID.
          </p>
        </section>

        <section>
          <h2 className="mb-2 text-lg font-semibold">Your choices and rights</h2>
          <ul className="mb-3 list-disc space-y-1 pl-5">
            <li>Type instead of speaking at any time, or mute the microphone.</li>
            <li>Download everything VoiceHR holds about you, or remove the readable details of your activity records.
              The bare record of what was submitted and when is kept for {info?.audit_retention_days ?? 400} days as
              proof of what was done on your behalf.</li>
            <li>For your HR record itself (leave history, balances), ask your HR team: they can show and correct it.</li>
            <li>Raise a concern or complaint with the contact below. In India you may also approach the Data Protection
              Board of India; in the EU, your data protection authority.</li>
          </ul>
          <div className="flex flex-wrap gap-2">
            <button type="button" className="btn-primary py-1.5" onClick={download} disabled={busy}>
              Download my data
            </button>
            <button type="button" className="btn-ghost py-1.5" onClick={erase} disabled={busy}>
              Remove my activity details
            </button>
          </div>
          {msg && <p role="status" className="mt-2 text-sm text-gunmetal-500">{msg}</p>}
        </section>

        <section>
          <h2 className="mb-2 text-lg font-semibold">Contact</h2>
          <p>
            {info?.contact ? (
              <>Privacy and grievance contact: <a className="text-teal underline" href={`mailto:${info.contact}`}>{info.contact}</a></>
            ) : (
              "Privacy and grievance contact: your HR team."
            )}
          </p>
          <p className="mt-2 text-xs text-gunmetal-300">Notice version {info?.notice_version ?? "-"}</p>
        </section>
      </main>
    </>
  );
}
