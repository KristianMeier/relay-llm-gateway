import react from "@vitejs/plugin-react";
import { defineConfig } from "vite";

// `npm run dev` talks to a gateway on RELAY_URL; in Docker, nginx does this job.
const relay = process.env.RELAY_URL ?? "http://127.0.0.1:8000";

export default defineConfig({
  plugins: [react()],
  server: {
    proxy: { "/v1": relay, "/learn": relay },
    fs: { allow: [".."] }, // the page shows excerpts of the real source files
  },
});
