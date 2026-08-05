import type { Config } from "tailwindcss";

// Dark base with a single green accent ramp. Everything in the UI picks from
// these two families so the graph, chat, and code views read as one surface.
const config: Config = {
  content: ["./app/**/*.{ts,tsx}", "./components/**/*.{ts,tsx}", "./lib/**/*.{ts,tsx}"],
  theme: {
    extend: {
      colors: {
        ink: {
          950: "#070b09", 900: "#0b110e", 850: "#0f1713",
          800: "#141d18", 700: "#1c2820", 600: "#27362c", 500: "#3a4d41",
        },
        acid: {
          400: "#7CFFB2", 500: "#34e08a", 600: "#1fbf6f", 700: "#149a58",
        },
        warn: { 400: "#ffc14d", 500: "#e8a020", 600: "#b87a12" },
      },
      fontFamily: {
        mono: ["ui-monospace", "SFMono-Regular", "Menlo", "monospace"],
      },
      boxShadow: {
        glow: "0 0 0 1px rgba(52,224,138,0.35), 0 0 24px -4px rgba(52,224,138,0.45)",
        "glow-soft": "0 0 18px -6px rgba(52,224,138,0.35)",
      },
      keyframes: {
        pulseGlow: {
          "0%,100%": { boxShadow: "0 0 0 1px rgba(52,224,138,0.35), 0 0 18px -6px rgba(52,224,138,0.35)" },
          "50%": { boxShadow: "0 0 0 1px rgba(124,255,178,0.7), 0 0 30px -2px rgba(124,255,178,0.6)" },
        },
        shimmer: { "0%": { backgroundPosition: "-500px 0" }, "100%": { backgroundPosition: "500px 0" } },
      },
      animation: {
        pulseGlow: "pulseGlow 2.2s ease-in-out infinite",
        shimmer: "shimmer 1.6s linear infinite",
      },
    },
  },
  plugins: [],
};
export default config;
