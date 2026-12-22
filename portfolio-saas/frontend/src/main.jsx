import React from "react";
import { createRoot } from "react-dom/client";
import App from "./App.jsx";
import MobileRuntime from "./MobileRuntime.jsx";
import { startErrorReporting } from "./errorReporting.js";
import { initTheme } from "./theme.js";
import "./index.css";

startErrorReporting();
initTheme();

// A page left open across a deploy asks for a script the server no longer has.
// A reload fetches the new index.html, which names the current ones. Once per
// minute at most, so a script that is really gone cannot reload in a loop.
window.addEventListener("vite:preloadError", (event) => {
  try {
    const last = Number(sessionStorage.getItem("chunk_reload")) || 0;
    if (Date.now() - last < 60000) return;
    sessionStorage.setItem("chunk_reload", String(Date.now()));
  } catch {
    return; // no way to count reloads, so do not start
  }
  event.preventDefault();
  window.location.reload();
});

createRoot(document.getElementById("root")).render(
  <React.StrictMode>
    <App />
    <MobileRuntime />
  </React.StrictMode>
);
