"use client";

import Link from "next/link";
import { useEffect, useState } from "react";
import { getConfig, regionName, type PrivacyInfo } from "@/lib/api";

const ACK_KEY = "vhr_privacy_notice"; // holds only the notice version the user has seen; no personal data

type Lang = "en" | "hi" | "te";

const TEXT: Record<Lang, { title: string; body: (city: string) => string[]; ok: string; more: string }> = {
  en: {
    title: "Before you start",
    body: (city) => [
      "You are talking to VoiceHR, an AI assistant, not a person.",
      `Your voice goes to Google Gemini (${city} region) only to understand you. It is not recorded, and Google does not train on it.`,
      "Nothing is submitted until you say yes or tap Confirm. You can type instead of speaking.",
    ],
    ok: "Start talking",
    more: "How your data is used",
  },
  hi: {
    title: "शुरू करने से पहले",
    body: (city) => [
      "आप VoiceHR से बात कर रहे हैं, जो एक AI सहायक है, कोई इंसान नहीं।",
      `आपकी आवाज़ सिर्फ़ आपकी बात समझने के लिए Google Gemini (${city} क्षेत्र) को जाती है। इसे रिकॉर्ड नहीं किया जाता, और Google इससे अपने मॉडल नहीं सिखाता।`,
      "आपके 'हाँ' कहने या Confirm दबाने से पहले कुछ भी जमा नहीं होता। आप बोलने की जगह लिख भी सकते हैं।",
    ],
    ok: "बात शुरू करें",
    more: "आपका डेटा कैसे इस्तेमाल होता है",
  },
  te: {
    title: "మొదలుపెట్టే ముందు",
    body: (city) => [
      "మీరు VoiceHR అనే AI సహాయకుడితో మాట్లాడుతున్నారు, మనిషితో కాదు.",
      `మీ మాట అర్థం చేసుకోవడానికి మాత్రమే మీ గొంతు Google Gemini (${city} ప్రాంతం)కి వెళ్తుంది. అది రికార్డ్ చేయబడదు, Google దానితో తన మోడల్‌లను నేర్పించదు.`,
      "మీరు 'అవును' అనే వరకు లేదా Confirm నొక్కే వరకు ఏదీ సమర్పించబడదు. మాట్లాడే బదులు టైప్ కూడా చేయవచ్చు.",
    ],
    ok: "మాట్లాడటం మొదలుపెట్టండి",
    more: "మీ డేటా ఎలా ఉపయోగించబడుతుంది",
  },
};

function initialLang(preferred?: string | null): Lang {
  if (preferred?.startsWith("hi")) return "hi";
  if (preferred?.startsWith("te")) return "te";
  return "en";
}

/** Whether the current notice version has been acknowledged in this browser. */
export function noticeSeen(version: string | undefined): boolean {
  if (!version || typeof window === "undefined") return false;
  try {
    return window.localStorage.getItem(ACK_KEY) === version;
  } catch {
    return false;
  }
}

/** Just-in-time notice shown before the microphone opens for the first time (and again when it changes). */
export function PrivacyNotice({
  preferredLanguage,
  onAccept,
  onClose,
}: {
  preferredLanguage?: string | null;
  onAccept: () => void;
  onClose: () => void;
}) {
  const [info, setInfo] = useState<PrivacyInfo | null>(null);
  const [lang, setLang] = useState<Lang>(initialLang(preferredLanguage));
  useEffect(() => {
    getConfig().then((c) => setInfo(c.privacy ?? null), () => setInfo(null));
  }, []);
  const t = TEXT[lang];
  const city = regionName(info?.region ?? "asia-south1");

  return (
    <div role="dialog" aria-modal="true" aria-labelledby="privacy-notice-title"
         className="fixed inset-0 z-30 flex items-end justify-center bg-gunmetal/30 p-4 sm:items-center">
      <div className="card w-full max-w-md p-5">
        <div className="mb-3 flex items-center justify-between gap-2">
          <h2 id="privacy-notice-title" className="text-base font-semibold text-gunmetal">{t.title}</h2>
          <div className="flex gap-1" role="group" aria-label="Language">
            {(["en", "hi", "te"] as Lang[]).map((l) => (
              <button key={l} type="button" onClick={() => setLang(l)} aria-pressed={lang === l}
                      className={`rounded-lg px-2 py-0.5 text-xs ${lang === l ? "bg-teal text-white" : "text-gunmetal-500"}`}>
                {l === "en" ? "English" : l === "hi" ? "हिंदी" : "తెలుగు"}
              </button>
            ))}
          </div>
        </div>
        <ul className="mb-4 list-disc space-y-1.5 pl-5 text-sm text-gunmetal">
          {t.body(city).map((line) => <li key={line}>{line}</li>)}
        </ul>
        <div className="flex items-center justify-between gap-3">
          <Link href="/privacy" className="text-sm text-teal underline underline-offset-2" target="_blank">
            {t.more}
          </Link>
          <div className="flex gap-2">
            <button type="button" className="btn-ghost py-1.5" onClick={onClose} aria-label="Close">✕</button>
            <button
              type="button"
              className="btn-primary py-1.5"
              onClick={() => {
                try {
                  if (info?.notice_version) window.localStorage.setItem(ACK_KEY, info.notice_version);
                } catch {
                  /* private mode: show again next time */
                }
                onAccept();
              }}
            >
              {t.ok}
            </button>
          </div>
        </div>
      </div>
    </div>
  );
}
