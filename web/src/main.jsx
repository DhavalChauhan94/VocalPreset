import React from "react";
import { createRoot } from "react-dom/client";
import "./index.css";
import App from "./App.jsx";
import Admin from "./Admin.jsx";
import { AuthProvider } from "./auth.jsx";

const Page = location.pathname.startsWith("/admin") ? Admin : App;
if (Page === Admin) {          // the admin page follows the theme picked on the main page
  let t = "system";
  try { t = localStorage.getItem("vp-theme") || "system"; } catch { /* private mode */ }
  if (t === "system") t = matchMedia("(prefers-color-scheme: light)").matches ? "light" : "dark";
  document.documentElement.dataset.theme = t;
}
createRoot(document.getElementById("root")).render(<AuthProvider><Page /></AuthProvider>);
