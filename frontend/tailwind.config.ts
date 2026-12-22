import type { Config } from "tailwindcss";

const config: Config = {
  content: ["./src/**/*.{js,ts,jsx,tsx,mdx}"],
  theme: {
    extend: {
      colors: {
        surface: "#0b0f17",
        panel: "#121826",
        border: "#1f293d",
      },
    },
  },
  plugins: [],
};

export default config;
