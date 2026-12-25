import { useState } from "react";
import { api, type GamesInfo, type SaveLocations, type WikiCandidate } from "../api";
import { t } from "../i18n";

/**
 * De dónde saca game-pal lo que sabe de un juego sin perfil: las wikis que el jugador acepta. Nada se busca ni se
 * descarga hasta que él lo pide, porque al buscar el nombre del juego llega a los sitios donde se busca.
 */
export function GameWikis({ active, onChanged }: { active: GamesInfo["active"]; onChanged: () => Promise<unknown> }) {
  const [candidates, setCandidates] = useState<WikiCandidate[] | null>(null);
  const [saves, setSaves] = useState<SaveLocations | null>(null);
  const [url, setUrl] = useState("");
  const [busy, setBusy] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [added, setAdded] = useState<string[]>([]);

  const run = async (what: string, action: () => Promise<unknown>) => {
    setBusy(what);
    setError(null);
    try {
      await action();
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(null);
    }
  };

  const search = () =>
    run("search", async () => {
      const found = await api.post<{ candidates: WikiCandidate[] }>("/api/games/wikis/discover");
      setCandidates(found.candidates);
    });

  const accept = (candidate: WikiCandidate) =>
    run(candidate.url, async () => {
      if (candidate.kind === "wiki") await api.post("/api/games/wikis", { url: candidate.url });
      // Un artículo no es una wiki donde buscar fichas: se añade como fuente y se lee una vez.
      else await api.post("/api/knowledge/sources", { url: candidate.url, depth: 0 });
      setAdded((list) => [...list, candidate.url]);
      await onChanged();
    });

  const addByUrl = () =>
    run("url", async () => {
      await api.post("/api/games/wikis", { url: url.trim() });
      setUrl("");
      await onChanged();
    });

  const remove = (wiki: string) =>
    run(wiki, async () => {
      await api.post("/api/games/wikis/remove", { url: wiki });
      await onChanged();
    });

  const lookSaves = () =>
    run("saves", async () => {
      setSaves(await api.post<SaveLocations>("/api/games/saves"));
    });

  const accepted = new Set(active.wikis.map((w) => w.url));
  const pending = candidates?.filter((c) => !accepted.has(c.url) && !added.includes(c.url)) ?? [];
  return (
    <div className="games">
      <p className="muted small">{t("wikis.text")}</p>
      {active.wikis.length > 0 && (
        <ul className="games-list">
          {active.wikis.map((wiki) => (
            <li key={wiki.api}>
              <div className="games-name">
                <strong>{wiki.name || wiki.url}</strong>
                <span className="muted small">
                  {new URL(wiki.api).hostname} · {wiki.language}
                  {!wiki.lookup && ` · ${t("wikis.nolookup")}`}
                </span>
              </div>
              <button disabled={busy !== null} onClick={() => void remove(wiki.api)}>
                {t("wikis.remove")}
              </button>
            </li>
          ))}
        </ul>
      )}
      <div className="row wrap">
        <button className={active.wikis.length ? "" : "primary"} disabled={busy !== null} onClick={() => void search()}>
          {busy === "search" ? t("wikis.searching") : t("wikis.search").replace("{game}", active.name ?? "")}
        </button>
        <button disabled={busy !== null} onClick={() => void lookSaves()}>
          {busy === "saves" ? t("wikis.searching") : t("wikis.saves")}
        </button>
      </div>
      <p className="muted small">{t("wikis.privacy")}</p>
      {candidates && pending.length === 0 && <p className="muted small">{t("wikis.none")}</p>}
      {pending.length > 0 && (
        <ul className="games-list">
          {pending.map((candidate) => (
            <li key={candidate.url}>
              <div className="games-name">
                <a href={candidate.url} target="_blank" rel="noreferrer noopener">
                  <strong>{candidate.name}</strong>
                </a>
                <span className="muted small">
                  {candidate.host} · {candidate.language}
                  {candidate.kind === "wiki"
                    ? ` · ${candidate.articles} ${t("wikis.pages")}`
                    : ` · ${t("wikis.article")}`}
                </span>
              </div>
              <button disabled={busy !== null} onClick={() => void accept(candidate)}>
                {t(candidate.kind === "wiki" ? "wikis.use" : "wikis.read")}
              </button>
            </li>
          ))}
        </ul>
      )}
      <div className="row">
        <input
          aria-label={t("wikis.url")}
          placeholder={t("wikis.url")}
          value={url}
          spellCheck={false}
          onChange={(e) => setUrl(e.target.value)}
        />
        <button disabled={busy !== null || !url.trim().startsWith("https://")} onClick={() => void addByUrl()}>
          {t("wikis.add")}
        </button>
      </div>
      {saves &&
        (saves.page && saves.url ? (
          <div className="games-adopt">
            <span className="small">
              {t("wikis.saves.found")}{" "}
              <a href={saves.url} target="_blank" rel="noreferrer noopener">
                PCGamingWiki · {saves.page}
              </a>
              {saves.paths.length === 0 && ` — ${t("wikis.saves.empty")}`}
              {saves.paths.map((p, i) => (
                <span className="block" key={i}>
                  <span className="muted">{p.system}:</span> <code>{p.path}</code>
                </span>
              ))}
            </span>
          </div>
        ) : (
          <p className="muted small">{t("wikis.saves.none")}</p>
        ))}
      {error && (
        <p className="error-text small" role="alert">
          {error}
        </p>
      )}
    </div>
  );
}
