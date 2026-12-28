/** @type {import('tailwindcss').Config} */
export default {
  content: ["./index.html", "./src/**/*.{ts,tsx}"],
  theme: {
    extend: {
      colors: {
        paper: "#F3EDDF",
        "paper-raised": "#FBF8F1",
        "paper-deep": "#E7DECB",
        ink: "#16231D",
        "ink-soft": "#42514A",
        "ink-faint": "#5B685F",
        rule: "#CFC3AD",
        "rule-soft": "#E2D8C6",
        stamp: "#B23A26",
        "stamp-deep": "#8C2B1B",
        indigo: "#27407A",
        "indigo-soft": "#E4E8F3",
        matched: "#1F6B4A",
        "matched-bg": "#E2EFE7",
        diff: "#8F550F",
        "diff-bg": "#F7EBD6",
        open: "#B23A26",
        "open-bg": "#F8E3DE",
        missing: "#5B3E8C",
        "missing-bg": "#ECE5F5",
        ambiguous: "#4F5B55",
        "ambiguous-bg": "#E9E5DC",
        rcm: "#6B5320",
        "rcm-bg": "#F1E9D4",
      },
      fontFamily: {
        display: ['"Fraunces"', "Georgia", "serif"],
        sans: ['"IBM Plex Sans"', "system-ui", "sans-serif"],
        mono: ['"IBM Plex Mono"', "ui-monospace", "monospace"],
      },
      boxShadow: {
        card: "0 1px 0 0 rgba(22,35,29,0.06), 0 18px 40px -30px rgba(22,35,29,0.45)",
        "card-lift": "0 2px 0 0 rgba(22,35,29,0.08), 0 26px 50px -32px rgba(22,35,29,0.5)",
      },
    },
  },
  plugins: [],
};
