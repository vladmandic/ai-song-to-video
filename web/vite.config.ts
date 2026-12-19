import preact from "@preact/preset-vite";
import { defineConfig } from "vite";

// Dev flow: `npm run dev` + a running `socials serve` on :8000; /api is proxied.
export default defineConfig({
  plugins: [preact()],
  server: {
    proxy: {
      "/api": {
        target: process.env.SOCIALS_API_URL || "http://localhost:8000",
        changeOrigin: true,
      },
    },
  },
});