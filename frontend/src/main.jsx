import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import { BrowserRouter } from "react-router";

// Archivo, self-hosted: weight and width axes, Latin fetched only when used.
import "@fontsource-variable/archivo/wdth.css";
// The only place tokens.css is imported. Component stylesheets use its variables.
import "./styles/tokens.css";
import "./styles/controls.css";
import App from "./App.jsx";
import { initMonitoring } from "./monitoring.js";

// Error tracking, only when VITE_SENTRY_DSN is set; it never blocks the first render.
initMonitoring();

createRoot(document.getElementById("root")).render(
  <StrictMode>
    <BrowserRouter>
      <App />
    </BrowserRouter>
  </StrictMode>,
);
