/// <reference types="vitest/config" />
import react from "@vitejs/plugin-react";
import { defineConfig } from "vite";

// Dev: every /api and /healthz request goes to the kmeval API (uvicorn :8090, DESIGN §8.1) unless
// the mock layer is on (`?mock=1` in the URL, or VITE_MOCK=1), in which case no request leaves the
// browser. Page navigations under /api are not proxied so SPA deep links still render.
const API_PORT = Number(process.env.KMEVAL_API_PORT ?? 8090);

const target = `http://127.0.0.1:${API_PORT}`;

export default defineConfig({
  plugins: [react()],
  server: {
    proxy: {
      "/api": { target, changeOrigin: false },
      "/healthz": { target, changeOrigin: false },
    },
  },
  test: {
    environment: "jsdom",
    globals: false,
    include: ["src/**/*.test.{ts,tsx}"],
  },
});
