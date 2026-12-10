import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

// Dev: UI on :5173, API proxied to :8000. Build output is copied to backend/static and served by FastAPI.
export default defineConfig({
  plugins: [react()],
  server: { proxy: { "/api": "http://localhost:8000" } },
  build: { outDir: "../backend/static", emptyOutDir: true },
});
