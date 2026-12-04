import react from "@vitejs/plugin-react";
import { defineConfig } from "vite";

// Dev server on loopback only; API calls go to the local FastAPI server (po-server serve, port 8000).
export default defineConfig({
  plugins: [react()],
  server: {
    host: "127.0.0.1",
    port: 5173,
    strictPort: true,
    proxy: { "/api": { target: "http://127.0.0.1:8000", changeOrigin: true } },
  },
  build: { outDir: "dist", sourcemap: false },
});
