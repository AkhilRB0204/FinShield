import { Readable } from "node:stream";
import { defineConfig, loadEnv, searchForWorkspaceRoot } from "vite";
import react from "@vitejs/plugin-react";
import { handle } from "./api/proxy.js";

/**
 * The same proxy as on Vercel (api/proxy.js), for `npm run dev`: /api/<path>
 * goes through its allow-list and gets the key from FINSHIELD_API_KEY. This runs
 * in Node only; nothing here is bundled into the page.
 */
function apiProxy() {
  return {
    name: "finshield-api-proxy",
    configureServer(server) {
      const loaded = loadEnv(server.config.mode, process.cwd(), "FINSHIELD_");
      const set = Object.fromEntries(Object.entries(loaded).filter(([, v]) => v));
      const env = { FINSHIELD_API_URL: "http://localhost:8000", ...set };
      server.middlewares.use("/api", async (req, res) => {
        const url = new URL(req.url, "http://localhost");
        url.searchParams.set("__path", url.pathname);
        const hasBody = req.method !== "GET" && req.method !== "HEAD";
        const request = new Request(`http://localhost/api/proxy${url.search}`, {
          method: req.method,
          headers: { ...req.headers, "x-real-ip": req.socket.remoteAddress ?? "" },
          body: hasBody ? Readable.toWeb(req) : undefined,
          duplex: "half",
        });
        const response = await handle(request, { env, requireKey: false });
        res.writeHead(response.status, Object.fromEntries(response.headers));
        if (!response.body) return res.end();
        for await (const chunk of response.body) res.write(chunk);
        res.end();
      });
    },
  };
}

export default defineConfig({
  plugins: [react(), apiProxy()],
  // The home page reads headline numbers from the committed evaluation outputs
  // in backend/evaluation/ at build time; the dev server must be allowed there.
  server: { fs: { allow: [searchForWorkspaceRoot(process.cwd()), "../backend/evaluation"] } },
  test: {
    environment: "jsdom",
    include: ["src/**/*.test.{js,jsx}"],
  },
});
