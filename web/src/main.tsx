import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import { BrowserRouter } from "react-router-dom";
import "../../design/tokens.css";
import "./fonts.css";
import "./app.css";
import App from "./App";
import { THEME_KEY } from "./shell/Shell";

// Before the first render; the CSP allows no inline script in index.html to do it earlier.
let theme: string | null = null;
try {
  theme = localStorage.getItem(THEME_KEY);
} catch {
  // storage blocked: follow the system setting
}
if (theme !== "light" && theme !== "dark") theme = matchMedia("(prefers-color-scheme: dark)").matches ? "dark" : "light";
document.documentElement.dataset.theme = theme;

createRoot(document.getElementById("root")!).render(
  <StrictMode>
    <BrowserRouter>
      <App />
    </BrowserRouter>
  </StrictMode>,
);
