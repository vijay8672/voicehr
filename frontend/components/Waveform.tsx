"use client";

import { useEffect, useRef } from "react";

/** Live waveform: teal for the user's mic, gunmetal while the agent speaks. */
export function Waveform({
  getAnalysers,
  active,
  speaking,
}: {
  getAnalysers: () => { mic: AnalyserNode | null; out: AnalyserNode | null };
  active: boolean;
  speaking: boolean;
}) {
  const ref = useRef<HTMLCanvasElement>(null);

  useEffect(() => {
    const canvas = ref.current;
    if (!canvas) return;
    const ctx = canvas.getContext("2d");
    if (!ctx) return;
    let raf = 0;
    const data = new Uint8Array(1024);
    const draw = () => {
      const dpr = window.devicePixelRatio || 1;
      const w = canvas.clientWidth;
      const h = canvas.clientHeight;
      if (canvas.width !== w * dpr) {
        canvas.width = w * dpr;
        canvas.height = h * dpr;
      }
      ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
      ctx.clearRect(0, 0, w, h);
      const { mic, out } = getAnalysers();
      const node = speaking ? out : mic;
      ctx.lineWidth = 2;
      ctx.strokeStyle = speaking ? "#1C393F" : "#027D89";
      ctx.beginPath();
      if (active && node) {
        node.getByteTimeDomainData(data);
        const n = node.fftSize;
        for (let i = 0; i < n; i++) {
          const x = (i / (n - 1)) * w;
          const y = h / 2 + (((data[i] ?? 128) - 128) / 128) * (h / 2) * 1.6;
          if (i === 0) ctx.moveTo(x, y);
          else ctx.lineTo(x, y);
        }
      } else {
        ctx.moveTo(0, h / 2);
        ctx.lineTo(w, h / 2);
        ctx.strokeStyle = "#DDE4E5";
      }
      ctx.stroke();
      raf = requestAnimationFrame(draw);
    };
    raf = requestAnimationFrame(draw);
    return () => cancelAnimationFrame(raf);
  }, [getAnalysers, active, speaking]);

  return <canvas ref={ref} className="h-14 w-full" aria-hidden />;
}
