import tailwindcss from "@tailwindcss/vite";
import react from "@vitejs/plugin-react";
import { defineConfig } from "vite";

// Node runs this file. The project has no Node type definitions, so declare the one global it reads.
declare const process: { env: Record<string, string | undefined> };

// The dev server proxies API calls to a running stack: the local one by default, or another with
// AGENTOS_API_URL=http://127.0.0.1:8091 npm run dev.
const api = process.env.AGENTOS_API_URL ?? "http://127.0.0.1:8080";

export default defineConfig({
  plugins: [react(), tailwindcss()],
  server: {
    proxy: Object.fromEntries(["/health", "/docs", "/openapi.json", "/v1"].map((path) => [path, api])),
  },
});
