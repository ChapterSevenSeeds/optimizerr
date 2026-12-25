import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import react from "@vitejs/plugin-react";
import { defineConfig, type Plugin } from "vite";

function mockStatsApi(): Plugin {
  return {
    name: "mock-stats-api",
    configureServer(server) {
      server.middlewares.use("/api/stats", (_request, response) => {
        response.setHeader("Content-Type", "application/json; charset=utf-8");
        response.setHeader("Cache-Control", "no-store");
        response.end(readFileSync(fileURLToPath(new URL("./mock-stats.json", import.meta.url))));
      });
    },
  };
}

export default defineConfig({
  plugins: [react(), mockStatsApi()],
  server: {
    port: 5173,
  },
});
