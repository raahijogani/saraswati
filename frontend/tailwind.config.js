/** @type {import('tailwindcss').Config} */
export default {
  content: [
    "./index.html",
    "./src/**/*.{js,ts,jsx,tsx}",
  ],
  theme: {
    colors: {
      transparent: "transparent",
      current: "currentColor",
      background: "#1a1b26",
      foreground: "#c0caf5",
      accent: "#ff9e64",
      correct: "#9ece6a",
      incorrect: "#f7768e",
    },
    fontFamily: {
      sans: ['"CMU Serif"', "serif"],
      serif: ['"CMU Serif"', "serif"],
      mono: ['"CMU Typewriter Text"', "monospace"],
    },
    extend: {
      boxShadow: {
        none: "none",
        focus: "0 0 0 2px #ff9e64",
      },
    },
  },
  plugins: [],
};
