import { useEffect, useState } from "react";
import { t } from "../i18n";

// Nombres del navegador (KeyboardEvent.key) → nombres que entienden los atajos globales (pynput).
const NAMED: Record<string, string> = {
  ArrowUp: "<up>",
  ArrowDown: "<down>",
  ArrowLeft: "<left>",
  ArrowRight: "<right>",
  PageUp: "<page_up>",
  PageDown: "<page_down>",
  Home: "<home>",
  End: "<end>",
  Insert: "<insert>",
  Delete: "<delete>",
  Backspace: "<backspace>",
  Tab: "<tab>",
  Enter: "<enter>",
  CapsLock: "<caps_lock>",
};
const MODIFIERS = ["Control", "Alt", "Shift", "Meta", "AltGraph", "OS"];

/**
 * Convierte una pulsación del navegador a la sintaxis de atajos de pynput: «<ctrl>+<alt>+p».
 * `null`: aún solo hay modificadores. `""`: la tecla no tiene equivalencia y no vale como atajo.
 */
export function toCombo(event: KeyboardEvent): string | null {
  if (MODIFIERS.includes(event.key)) return null;
  const parts: string[] = [];
  if (event.ctrlKey) parts.push("<ctrl>");
  if (event.altKey) parts.push("<alt>");
  if (event.shiftKey) parts.push("<shift>");
  if (event.metaKey) parts.push("<cmd>");
  const code = event.code;
  let key: string;
  if (/^F([1-9]|1\d|20)$/.test(event.key)) key = `<${event.key.toLowerCase()}>`;
  else if (code === "Space") key = "<space>";
  else if (code.startsWith("Key")) key = code.slice(3).toLowerCase();
  else if (code.startsWith("Digit")) key = code.slice(5);
  else if (NAMED[event.key]) key = NAMED[event.key]!;
  else if (event.key.length === 1 && event.key !== "+" && event.key !== "<" && event.key !== ">") key = event.key.toLowerCase();
  else return "";
  parts.push(key);
  return parts.join("+");
}

export function ComboInput({ value, onChange }: { value: string; onChange: (combo: string) => void }) {
  const [recording, setRecording] = useState(false);
  const [rejected, setRejected] = useState(false);
  useEffect(() => {
    if (!recording) return;
    const handler = (event: KeyboardEvent) => {
      event.preventDefault();
      // Esc sola cancela: nunca se graba como atajo (se la quitaría a todos los juegos).
      if (event.key === "Escape") {
        setRecording(false);
        return;
      }
      const combo = toCombo(event);
      if (combo === null) return;
      if (combo === "") {
        setRejected(true);
        return;
      }
      setRejected(false);
      onChange(combo);
      setRecording(false);
    };
    window.addEventListener("keydown", handler);
    return () => window.removeEventListener("keydown", handler);
  }, [recording, onChange]);
  return (
    <>
      <div className="row">
        <input value={value} onChange={(e) => onChange(e.target.value)} spellCheck={false} />
        <button
          onClick={() => {
            setRejected(false);
            setRecording(!recording);
          }}
          className={recording ? "primary" : ""}
          aria-pressed={recording}
        >
          {recording ? t("common.cancel") : t("voice.ptt.record")}
        </button>
      </div>
      {recording && (
        <span className={rejected ? "error-text small" : "field-hint"} role="status">
          {rejected ? t("voice.ptt.unsupported") : t("voice.ptt.recording")}
        </span>
      )}
    </>
  );
}
