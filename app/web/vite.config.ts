import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

export default defineConfig(({ mode }) => ({
  plugins: [react()],
  base: "/",
  build: {
    // The mock build is for tests only and lies elsewhere, so that it cannot be packed by mistake.
    outDir: mode === "mock" ? "dist-mock" : "dist",
    emptyOutDir: true,
    sourcemap: false,
    target: "es2022",
  },
  server: {
    host: "127.0.0.1",
    port: 5173,
    strictPort: true,
    proxy: {
      "/api": {
        target: "http://127.0.0.1:8790",
        changeOrigin: false,
      },
      "/__mock__": {
        target: "http://127.0.0.1:8790",
        changeOrigin: false,
      },
    },
  },
}));
