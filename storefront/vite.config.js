import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

export default defineConfig({
  plugins: [react()],
  server: {
    host: "0.0.0.0",
    port: 4000,
    strictPort: true,
    hmr: {
      host: "localhost",
      clientPort: 4000
    },
    watch: {
      usePolling: true,
      interval: 300
    },
    proxy: {
      "/graphql": {
        target: "http://api:3000",
        changeOrigin: true
      },
      "/files": {
        target: "http://api:3000",
        changeOrigin: true
      }
    }
  }
});