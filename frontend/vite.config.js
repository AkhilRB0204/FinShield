import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

export default defineConfig({
  plugins: [react()],
  test: {
    environment: "jsdom",
    include: ["src/**/*.test.{js,jsx}"],
    // The API client logs its base URL once on load; tests need no address.
    env: { VITE_API_URL: "http://api.test" },
  },
});
