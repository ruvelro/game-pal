import { useCallback, useEffect, useState } from "react";
import { api, type GamesInfo, type OpenGame } from "../api";
import { t, type Key } from "../i18n";
import { GameWikis } from "./GameWikis";

const KIND: Record<OpenGame["kind"], Key> = {
  profile: "games.kind.profile",
  library: "games.kind.library",
  known: "games.kind.known",
  window: "games.kind.window",
};

/** Cuánto sabe game-pal de un juego, del 0 (solo su nombre) al 3 (lee la partida). */
export function LevelBadge({ level }: { level: number }) {
  return (
    <span className={`origin ${level >= 2 ? "o-save" : level === 1 ? "o-player" : ""}`} title={t(`games.level.${level}.hint` as Key)}>
      {t(`games.level.${level}` as Key)}
    </span>
  );
}

/** Un perfil hecho sin probarlo con el juego: se dice donde se elige. */
export function Unverified() {
  return (
    <span className="origin o-player" title={t("games.unverified.hint")}>
      {t("games.unverified")}
    </span>
  );
}

/**
 * A qué se está jugando y qué juegos hay abiertos. Los que game-pal reconoce (por perfil, por Steam o porque ya se
 * confirmaron) se eligen con un clic; una ventana que solo parece un juego se propone, y el jugador le pone nombre.
 */
export function GamePicker({ onChanged, manage = false }: { onChanged: () => Promise<unknown>; manage?: boolean }) {
  const [info, setInfo] = useState<GamesInfo | null>(null);
  const [names, setNames] = useState<Record<number, string>>({});
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [note, setNote] = useState<string | null>(null);

  const load = useCallback(() => {
    api
      .get<GamesInfo>("/api/games")
      .then(setInfo)
      .catch(() => undefined);
  }, []);

  useEffect(() => {
    load();
    const id = window.setInterval(load, 4000);
    return () => window.clearInterval(id);
  }, [load]);

  const act = async (run: () => Promise<unknown>) => {
    setBusy(true);
    setError(null);
    try {
      await run();
      await onChanged();
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(false);
      load();
    }
  };

  const choose = (game: OpenGame) =>
    act(() => {
      if (game.kind === "profile") return api.post("/api/games/select", { profile: game.profile });
      if (game.kind === "known") return api.post("/api/games/select", { game: game.game });
      return api.post("/api/games/select", { window: game.window, name: names[game.window] ?? game.name });
    });

  const adopt = () =>
    act(async () => {
      const done = await api.post<{ knowledge: boolean; knowledge_kept: boolean }>("/api/games/adopt");
      setNote(t(done.knowledge_kept ? "games.adopt.kept" : "games.adopt.done"));
    });

  if (!info) return null;
  const { active, open, known, unassigned } = info;
  const loose = unassigned.sources + unassigned.sessions + unassigned.lessons;
  return (
    <div className="games">
      <p className="games-active">
        {active.name ? (
          <>
            {t("games.playing")} <strong>{active.name}</strong> <LevelBadge level={active.level} />
            {!active.verified && <> <Unverified /></>}
          </>
        ) : (
          <span className="muted">{t("games.none")}</span>
        )}
      </p>
      {active.name && (
        <p className="muted small">
          {t(`games.level.${active.level}.hint` as Key)}
          {!active.verified && ` ${t("games.unverified.hint")}`}
        </p>
      )}
      {open.length === 0 ? (
        <p className="muted small">{t("games.open.empty")}</p>
      ) : (
        <ul className="games-list">
          {open.map((game) => (
            <li key={game.window}>
              <div className="games-name">
                {game.kind === "window" ? (
                  <input
                    aria-label={t("games.name")}
                    value={names[game.window] ?? game.name}
                    maxLength={80}
                    onChange={(e) => setNames({ ...names, [game.window]: e.target.value })}
                  />
                ) : (
                  <strong>{game.name}</strong>
                )}
                <span className="muted small">
                  {t(KIND[game.kind])}
                  {game.kind === "window" && game.process ? ` · ${game.process}` : ""}
                </span>
              </div>
              {game.kind !== "window" && <LevelBadge level={game.level} />}
              {!game.verified && <Unverified />}
              {game.active ? (
                <span className="muted small">{t("games.inuse")}</span>
              ) : (
                <button disabled={busy} onClick={() => void choose(game)}>
                  {t(game.kind === "window" ? "games.confirm" : "games.use")}
                </button>
              )}
            </li>
          ))}
        </ul>
      )}
      {loose > 0 && active.game && (
        <div className="games-adopt">
          <span className="small">
            {t("games.adopt.text")
              .replace("{sources}", String(unassigned.sources))
              .replace("{memory}", String(unassigned.sessions + unassigned.lessons))}
          </span>
          <button disabled={busy} onClick={() => void adopt()}>
            {t("games.adopt.button").replace("{game}", active.name ?? "")}
          </button>
        </div>
      )}
      {note && <p className="muted small">{note}</p>}
      {error && (
        <p className="error-text small" role="alert">
          {error}
        </p>
      )}
      {manage && active.game && (
        <details className="games-known" open>
          <summary>{t("wikis.title")}</summary>
          <GameWikis active={active} onChanged={async () => load()} />
        </details>
      )}
      {manage && known.length > 0 && (
        <details className="games-known">
          <summary>{t("games.known")}</summary>
          <p className="muted small">{t("games.known.hint")}</p>
          <ul className="games-list">
            {known.map((game) => (
              <li key={game.id}>
                <div className="games-name">
                  <strong>{game.name}</strong>
                  <span className="muted small">{t(game.source === "steam" ? "games.kind.library" : "games.kind.known")}</span>
                </div>
                <button disabled={busy} onClick={() => void act(() => api.delete(`/api/games/${game.id}`))}>
                  {t("games.forget")}
                </button>
              </li>
            ))}
          </ul>
        </details>
      )}
    </div>
  );
}
