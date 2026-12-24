import type { LiveState } from "../store";

/** Barra de las descargas que se anuncian como estado (modelos de voz, de búsqueda…), para que no parezca que se ha colgado. */
export function StatusDownloads({ live }: { live: LiveState }) {
  const active = Object.values(live.statuses).filter(
    // Una descarga se reconoce por su progreso, no por el texto del aviso (que depende del idioma).
    (status) => status && status.state === "starting" && status.progress != null,
  );
  if (active.length === 0) return null;
  return (
    <div className="status-downloads" role="status">
      {active.map((status) =>
        status ? (
          <div key={status.component} className="status-download">
            <span className="small">{status.detail}</span>
            <div className={status.progress == null ? "bar indeterminate" : "bar"}>
              <span style={{ width: `${Math.round((status.progress ?? 0.3) * 100)}%` }} />
            </div>
          </div>
        ) : null,
      )}
    </div>
  );
}
