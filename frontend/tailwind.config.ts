import type { Config } from "tailwindcss";

const config: Config = {
  content: ["./app/**/*.{ts,tsx}", "./components/**/*.{ts,tsx}"],
  theme: {
    extend: {
      colors: {
        ivory: "#F7F6F2",
        teal: { DEFAULT: "#027D89", 50: "#E6F4F5", 100: "#CCE8EB", 600: "#027D89", 700: "#026670", 800: "#014E56" },
        gunmetal: { DEFAULT: "#1C393F", 500: "#4E6A70", 300: "#8FA3A7", 100: "#DDE4E5" },
        amber: { soft: "#B7791F" },
        rose: { soft: "#B4423A" },
      },
      fontFamily: {
        sans: ["ui-sans-serif", "system-ui", "-apple-system", "Segoe UI", "Noto Sans", "Noto Sans Telugu", "Noto Sans Devanagari", "sans-serif"],
        mono: ["ui-monospace", "SFMono-Regular", "Menlo", "monospace"],
      },
      boxShadow: {
        glass: "0 1px 0 rgba(255,255,255,0.6) inset, 0 8px 24px -12px rgba(28,57,63,0.25)",
      },
    },
  },
  plugins: [],
};

export default config;
