import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import { App } from "./App";
import { uiLanguage } from "./i18n";
import "./styles.css";

// El idioma del documento es el de la interfaz: lo usan los lectores de pantalla y la corrección ortográfica.
document.documentElement.lang = uiLanguage;

createRoot(document.getElementById("root")!).render(
  <StrictMode>
    <App />
  </StrictMode>,
);
