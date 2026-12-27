import react from "@vitejs/plugin-react";
import { defineConfig } from "vite";

export default defineConfig({
  plugins: [react()],
  server: {
    // `npm run dev` uses a locally running `python src/main.py server`.
    proxy: { "/api": { target: "http://localhost:8080", ws: true } },
  },
});
