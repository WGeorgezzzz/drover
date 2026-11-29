import { createRoot } from "react-dom/client";
import AppShell from "./layout/AppShell";
import "./style.css";
createRoot(document.getElementById("root")!).render(<AppShell />);

if (location.port !== "5173" && "serviceWorker" in navigator) {
  window.addEventListener("load", () => {
    navigator.serviceWorker.register("/sw.js", { scope: "/" }).catch(() => {});
  });
}
