import { defineConfig, searchForWorkspaceRoot } from "vite";
import react from "@vitejs/plugin-react";

export default defineConfig({
  plugins: [react()],
  // The home page reads headline numbers from the committed evaluation outputs
  // in backend/evaluation/ at build time; the dev server must be allowed there.
  server: { fs: { allow: [searchForWorkspaceRoot(process.cwd()), "../backend/evaluation"] } },
  test: {
    environment: "jsdom",
    include: ["src/**/*.test.{js,jsx}"],
    // The API client logs its base URL once on load; tests need no address.
    env: { VITE_API_URL: "http://api.test" },
  },
});
