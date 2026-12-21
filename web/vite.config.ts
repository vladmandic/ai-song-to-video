import preact from "@preact/preset-vite";
import { defineConfig } from "vite";

// Dev flow: `npm run dev` + a running `socials serve` on :8000; /api is proxied.
const proxy = {
  "/api": {
    target: process.env.SOCIALS_API_URL || "http://localhost:8000",
    changeOrigin: true,
  },
};

export default defineConfig({
  plugins: [preact()],
  resolve: {
    alias: {
      // react-json-view-lite ships against React; preact/compat is a drop-in
      react: "preact/compat",
      "react-dom": "preact/compat",
      "react-dom/test-utils": "preact/test-utils",
      "react/jsx-runtime": "preact/jsx-runtime",
    },
  },
  server: { proxy },
  preview: { proxy },
});