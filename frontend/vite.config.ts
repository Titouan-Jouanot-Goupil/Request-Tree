import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

// In development the API runs separately (uvicorn on 8080) and is proxied here.
// In production the built bundle is served by that same FastAPI process, so the
// relative /api paths work unchanged.
export default defineConfig({
  // Relative asset URLs. Combined with the <base> tag the server injects, the
  // same bundle works at "/" or under any reverse-proxy sub-path without being
  // rebuilt -- which keeps BASE_PATH a runtime setting like everything else.
  base: "./",
  plugins: [react()],
  server: {
    port: 5173,
    proxy: {
      "/api": {
        target: process.env.API_ORIGIN ?? "http://127.0.0.1:8080",
        changeOrigin: true,
      },
    },
  },
  build: { outDir: "dist", sourcemap: false, chunkSizeWarningLimit: 1200 },
});
