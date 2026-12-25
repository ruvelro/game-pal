import { useCallback, useEffect, useState } from "react";
import { api, isRemote, validKey, type AppConfig, type LocalServer } from "../api";
import { EnginePanel, useEngine } from "../components/Engine";
import { ConnectionTest, ServerKey } from "../components/ConnectionTest";
import { Advanced, Card, Field, LoadError, PageHeader, SaveStatus, radioKeys } from "../components/ui";
import { t, type Key } from "../i18n";
import { useConfig, type LiveState } from "../store";

type Cloud = "openai" | "anthropic" | "openrouter";
type ProviderName = "local" | Cloud;
type Role = "reasoning" | "fast" | "vision";

const CLOUDS: Array<[Cloud, string, string]> = [
  ["openai", "OpenAI", "https://platform.openai.com/api-keys"],
  ["anthropic", "Anthropic (Claude)", "https://platform.claude.com/settings/keys"],
  ["openrouter", "OpenRouter", "https://openrouter.ai/keys"],
];
type Mode = "local" | "cloud" | "hybrid";
const MODES: Array<[Mode, Key, Key]> = [
  ["local", "models.where.local", "models.where.local.hint"],
  ["cloud", "models.where.cloud", "models.where.cloud.hint"],
  ["hybrid", "models.where.hybrid", "models.where.hybrid.hint"],
];

/** Qué modo sencillo corresponde al enrutado actual; null si es una combinación a medida. */
/** Nombre y puerto de una dirección, como los guarda el servidor en `provider.key_host`. */
function serverHost(url: string): string {
  try {
    return new URL(url.trim()).host.toLowerCase();
  } catch {
    return "";
  }
}

function modeOf(routing: AppConfig["routing"]): Mode | null {
  const { reasoning, fast, vision } = routing;
  if (reasoning.provider === "local" && fast.provider === "local" && vision.provider === "local") return "local";
  if (reasoning.provider !== "local" && fast.provider !== "local") return "cloud";
  if (reasoning.provider !== "local" && fast.provider === "local") return "hybrid";
  return null;
}
const ROLES: Array<[Role, Key, Key]> = [
  ["reasoning", "models.role.reasoning", "models.role.reasoning.hint"],
  ["fast", "models.role.fast", "models.role.fast.hint"],
  ["vision", "models.role.vision", "models.role.vision.hint"],
];
function ModelPicker({
  value,
  models,
  onChange,
  placeholder,
  recommended,
}: {
  value: string;
  models: string[] | undefined;
  onChange: (v: string) => void;
  placeholder?: string;
  recommended?: string | null;
}) {
  if (models && models.length > 0) {
    return (
      <select value={value} onChange={(e) => onChange(e.target.value)}>
        <option value="">{placeholder ?? "—"}</option>
        {models.map((m) => (
          <option key={m} value={m}>
            {m === recommended ? `${m} · ${t("models.recommended")}` : m}
          </option>
        ))}
      </select>
    );
  }
  return <input value={value} placeholder={placeholder} onChange={(e) => onChange(e.target.value)} spellCheck={false} />;
}

function CloudCard({
  id,
  label,
  link,
  configured,
  config,
  setConfig,
  onKey,
}: {
  id: Cloud;
  label: string;
  link: string;
  configured: boolean;
  config: AppConfig;
  setConfig: (c: AppConfig) => void;
  onKey: () => void;
}) {
  const [key, setKey] = useState("");
  const [models, setModels] = useState<string[]>();
  const [error, setError] = useState<string | null>(null);
  const cloud = config.cloud[id];
  const update = (patch: Partial<typeof cloud>) =>
    setConfig({ ...config, cloud: { ...config.cloud, [id]: { ...cloud, ...patch } } });

  const saveKey = async () => {
    setError(null);
    try {
      await api.put(`/api/providers/${id}/key`, { key: key.trim() });
      setKey("");
      onKey();
    } catch (e) {
      setError((e as Error).message);
    }
  };
  const findModels = async () => {
    setError(null);
    try {
      setModels((await api.get<{ models: string[] }>(`/api/providers/${id}/models`)).models);
    } catch (e) {
      setError((e as Error).message);
    }
  };

  return (
    <Card title={label}>
      <div className="row wrap">
        <span className={`chip-static ${configured ? "" : "warn"}`}>
          {configured ? t("models.key.ok") : t("models.key.missing")}
        </span>
        <a className="small" href={link} target="_blank" rel="noreferrer noopener">
          {t("models.key.get")}
        </a>
      </div>
      <Field label={t("models.key")} hint={t("models.key.hint")}>
        <div className="row">
          <input type="password" autoComplete="off" value={key} onChange={(e) => setKey(e.target.value)} placeholder="sk-…" />
          <button onClick={() => void saveKey()} disabled={!validKey(key)}>
            {t("common.save")}
          </button>
          {configured && (
            <button onClick={() => void api.del(`/api/providers/${id}/key`).then(onKey)}>{t("kn.remove")}</button>
          )}
        </div>
        {key.trim().length >= 8 && !validKey(key) && <span className="error-text small">{t("models.key.invalid")}</span>}
      </Field>
      {configured && (
        <>
          <div>
            <button onClick={() => void findModels()}>{t("models.load")}</button>
          </div>
          <Field label={t("models.role.reasoning")}>
            <ModelPicker
              value={cloud.model}
              models={models}
              onChange={(model) => update({ model })}
              placeholder={id === "anthropic" ? "claude-opus-5-5" : ""}
            />
          </Field>
          <Advanced>
            <Field label={t("models.role.fast")}>
              <ModelPicker
                value={cloud.fast_model}
                models={models}
                onChange={(fast_model) => update({ fast_model })}
                placeholder={id === "anthropic" ? "claude-haiku-5-5" : t("models.same")}
              />
            </Field>
            <Field label={t("models.role.vision")}>
              <ModelPicker
                value={cloud.vision_model}
                models={models}
                onChange={(vision_model) => update({ vision_model })}
                placeholder={t("models.same")}
              />
            </Field>
          </Advanced>
        </>
      )}
      {configured && <ConnectionTest target={id} model={cloud.model} onModels={setModels} />}
      {error && <p className="error-text small">{error}</p>}
    </Card>
  );
}

function ManagedModels({
  config,
  setConfig,
  live,
}: {
  config: AppConfig;
  setConfig: (c: AppConfig) => void;
  live: LiveState;
}) {
  const { engine, reload } = useEngine(live);
  const installed = engine?.models.filter((m) => m.installed) ?? [];
  const provider = config.provider;
  const update = (patch: Partial<typeof provider>) => setConfig({ ...config, provider: { ...provider, ...patch } });
  const picker = (field: "model" | "fast_model" | "vision_model", vision = false) => (
    <select value={provider[field]} onChange={(e) => update({ [field]: e.target.value })}>
      <option value="">{field === "model" ? "—" : t("models.none.option")}</option>
      {installed
        .filter((m) => !vision || m.vision)
        .map((m) => (
          <option key={m.id} value={m.id}>
            {m.name}
          </option>
        ))}
    </select>
  );
  return (
    <>
      <EnginePanel live={live} onChange={reload} />
      <Field label={t("models.role.reasoning")}>{picker("model")}</Field>
      <Advanced>
        <Field label={t("models.fast")} hint={t("models.fast.hint")}>
          {picker("fast_model")}
        </Field>
        <Field label={t("models.vision")} hint={t("models.vision.hint")}>
          {picker("vision_model", true)}
        </Field>
      </Advanced>
    </>
  );
}

const LENGTHS: Array<[number, Key]> = [
  [300, "gen.length.300"],
  [500, "gen.length.500"],
  [1000, "gen.length.1000"],
  [2000, "gen.length.2000"],
];
const BUDGETS = [1024, 2048, 4096, 8192];

interface Thinking {
  model: string;
  reasons: boolean | null;
  can_disable: boolean | null;
}

/** Largo de las respuestas y razonamiento: cuánto escribe y cuánto piensa el modelo. */
function GenerationCard({
  config,
  setConfig,
  saved,
}: {
  config: AppConfig;
  setConfig: (c: AppConfig) => void;
  saved: boolean;
}) {
  const generation = config.generation;
  const update = (patch: Partial<typeof generation>) =>
    setConfig({ ...config, generation: { ...generation, ...patch } });
  const [thinking, setThinking] = useState<Thinking | null>(null);
  const routed = `${config.routing.reasoning.provider}:${config.provider.model}`;
  useEffect(() => setThinking(null), [routed]);
  // El servidor contesta sobre el modelo ya guardado: se pregunta al cargar y tras cada guardado, no al teclear.
  useEffect(() => {
    let stale = false;
    api
      .get<Thinking>("/api/provider/thinking")
      .then((data) => !stale && setThinking(data))
      .catch(() => undefined);
    return () => {
      stale = true;
    };
  }, [saved]);

  // Un valor a mano en config.yaml también se muestra, aunque no sea uno de los habituales.
  const lengths = LENGTHS.some(([n]) => n === generation.answer_tokens)
    ? LENGTHS
    : [...LENGTHS, [generation.answer_tokens, null] as [number, null]];
  const budgets = BUDGETS.includes(generation.thinking_tokens) ? BUDGETS : [...BUDGETS, generation.thinking_tokens];
  const model = thinking?.model ?? "";
  let status = "";
  if (thinking && model) {
    if (thinking.reasons === true) {
      status = `${t("gen.status.reasons").replace("{model}", model)} ${t(
        thinking.can_disable === false ? "gen.status.reasons.always" : "gen.status.reasons.off",
      )}`;
    } else if (thinking.reasons === false) {
      status = t("gen.status.plain").replace("{model}", model);
    } else {
      status = t("gen.status.unknown").replace("{model}", model);
    }
  }

  return (
    <Card title={t("gen.title")}>
      <Field label={t("gen.length")} hint={t("gen.length.hint")}>
        <select
          value={generation.answer_tokens}
          onChange={(e) => update({ answer_tokens: Number(e.target.value) })}
        >
          {lengths.map(([n, label]) => (
            <option key={n} value={n}>
              {label ? t(label) : `${n} ${t("gen.budget.tokens")}`}
            </option>
          ))}
        </select>
      </Field>
      <label className="check">
        <input
          type="checkbox"
          checked={generation.thinking}
          onChange={(e) => update({ thinking: e.target.checked })}
        />
        <span>
          {t("gen.thinking")}
          <span className="field-hint block">{t("gen.thinking.hint")}</span>
        </span>
      </label>
      {status && <p className="muted small">{status}</p>}
      <Field label={t("gen.look")} hint={t("gen.look.hint")}>
        <select value={generation.look} onChange={(e) => update({ look: e.target.value as typeof generation.look })}>
          <option value="auto">{t("gen.look.auto")}</option>
          <option value="always">{t("gen.look.always")}</option>
          <option value="asked">{t("gen.look.asked")}</option>
        </select>
      </Field>
      <Advanced>
        <Field label={t("gen.budget")} hint={t("gen.budget.hint")}>
          <select
            value={generation.thinking_tokens}
            onChange={(e) => update({ thinking_tokens: Number(e.target.value) })}
            disabled={!generation.thinking}
          >
            {budgets.map((n) => (
              <option key={n} value={n}>
                {n} {t("gen.budget.tokens")}
              </option>
            ))}
          </select>
        </Field>
      </Advanced>
    </Card>
  );
}

export function Models({ live }: { live: LiveState }) {
  const { config, setConfig, save, error, saved, saving } = useConfig();
  const [keys, setKeys] = useState<Record<Cloud | "server", boolean>>({
    openai: false,
    anthropic: false,
    openrouter: false,
    server: false,
  });
  const [serverKey, setServerKey] = useState("");
  const [summary, setSummary] = useState("");
  const [localModels, setLocalModels] = useState<string[]>();
  const [localError, setLocalError] = useState<string | null>(null);
  const [servers, setServers] = useState<LocalServer[]>();

  const loadProviders = useCallback(() => {
    api
      .get<{ keys: Record<Cloud | "server", boolean>; summary: string }>("/api/providers")
      .then((data) => {
        setKeys(data.keys);
        setSummary(data.summary);
      })
      .catch(() => undefined);
  }, []);
  useEffect(loadProviders, [loadProviders]);
  useEffect(() => {
    if (saved) loadProviders();
  }, [saved, loadProviders]);

  const discover = useCallback(() => {
    setServers(undefined);
    api
      .get<{ servers: LocalServer[] }>("/api/providers/local/discover")
      .then((data) => setServers(data.servers))
      .catch(() => setServers([]));
  }, []);
  useEffect(discover, [discover]);

  if (!config) return <LoadError error={error} />;
  const provider = config.provider;
  const updateLocal = (patch: Partial<typeof provider>) => setConfig({ ...config, provider: { ...provider, ...patch } });
  // Los modelos son de cada motor: se vacían al cambiar de uno a otro, no al pulsar el que ya está elegido.
  const changeKind = (kind: typeof provider.kind) => {
    if (provider.kind !== kind) updateLocal({ kind, model: "", fast_model: "", vision_model: "" });
  };
  const current = servers?.find((server) => server.url === provider.base_url.replace(/\/+$/, ""));
  const shownModels = localModels ?? current?.models;
  const chooseServer = (server: LocalServer) => {
    const model = server.models.includes(provider.model) ? provider.model : (server.recommended ?? "");
    updateLocal({ base_url: server.url, model });
    setLocalModels(server.models);
    setLocalError(null);
  };
  // La nube que se usa: la que ya responde, o la primera con clave.
  const routed = config.routing.reasoning.provider;
  const cloud = ((routed !== "local" && keys[routed] ? routed : null) ??
    CLOUDS.find(([id]) => keys[id])?.[0] ??
    null) as Cloud | null;
  const mode = modeOf(config.routing);

  const applyPreset = (preset: Mode | "backup") => {
    const other: ProviderName = cloud ?? "local";
    const r = (main: ProviderName, fallback: ProviderName | "none" = "none") => ({ provider: main, fallback });
    const routing =
      preset === "local"
        ? { reasoning: r("local"), fast: r("local"), vision: r("local") }
        : preset === "backup"
          ? { reasoning: r("local", other), fast: r("local", other), vision: r("local") }
          : preset === "hybrid"
            ? { reasoning: r(other, "local"), fast: r("local", other), vision: r("local") }
            : { reasoning: r(other, "local"), fast: r(other, "local"), vision: r(other, "local") };
    setConfig({ ...config, routing });
  };

  const setRoute = (role: Role, patch: Partial<AppConfig["routing"][Role]>) =>
    setConfig({ ...config, routing: { ...config.routing, [role]: { ...config.routing[role], ...patch } } });

  const findLocal = async () => {
    setLocalError(null);
    if (await save(config)) {
      try {
        setLocalModels((await api.get<{ models: string[] }>("/api/providers/local/models")).models);
      } catch (e) {
        setLocalError((e as Error).message);
      }
    }
  };

  const usesCloud = Object.values(config.routing).some(
    (route) => route.provider !== "local" || (route.fallback !== "none" && route.fallback !== "local"),
  );

  const providerOptions = (
    <>
      <option value="local">{t("models.local")}</option>
      {CLOUDS.map(([id, name]) => (
        <option key={id} value={id} disabled={!keys[id]}>
          {name}
        </option>
      ))}
    </>
  );
  const modeHint = MODES.find(([id]) => id === mode)?.[2];

  return (
    <>
      <PageHeader title={t("models.title")} subtitle={t("models.subtitle")} />
      <Card title={t("models.where")}>
        <div className="row wrap">
          {MODES.map(([id, label]) => (
            <button
              key={id}
              className={mode === id ? "chip active" : "chip"}
              onClick={() => applyPreset(id)}
              disabled={id !== "local" && !cloud}
            >
              {t(label)}
            </button>
          ))}
        </div>
        <p className="muted small">{modeHint ? t(modeHint) : t("models.where.custom")}</p>
        {!cloud && <p className="muted small">{t("models.preset.needkey")}</p>}
        {summary && <p className="small">{summary}</p>}
        {usesCloud && <p className="notice small">{t("models.cloud.privacy")}</p>}
        <Advanced>
          <div className="row wrap">
            <button className="chip" onClick={() => applyPreset("backup")} disabled={!cloud}>
              {t("models.preset.backup")}
            </button>
          </div>
          <table className="candidates routes">
            <thead>
              <tr>
                <th>{t("models.task")}</th>
                <th>{t("models.main")}</th>
                <th>{t("models.fallback")}</th>
              </tr>
            </thead>
            <tbody>
              {ROLES.map(([role, label, hint]) => (
                <tr key={role}>
                  <td>
                    <strong>{t(label)}</strong>
                    <div className="muted small">{t(hint)}</div>
                  </td>
                  <td>
                    <select
                      value={config.routing[role].provider}
                      onChange={(e) => setRoute(role, { provider: e.target.value as ProviderName })}
                      aria-label={`${t(label)} · ${t("models.main")}`}
                    >
                      {providerOptions}
                    </select>
                  </td>
                  <td>
                    <select
                      value={config.routing[role].fallback}
                      onChange={(e) => setRoute(role, { fallback: e.target.value as ProviderName | "none" })}
                      aria-label={`${t(label)} · ${t("models.fallback")}`}
                    >
                      <option value="none">{t("models.fallback.none")}</option>
                      {providerOptions}
                    </select>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
          <label className="check">
            <input
              type="checkbox"
              checked={config.cloud.allow_images}
              onChange={(e) => setConfig({ ...config, cloud: { ...config.cloud, allow_images: e.target.checked } })}
            />
            {t("models.images")}
          </label>
        </Advanced>
      </Card>

      <Card title={t("models.local.title")}>
        <div className="row wrap" role="radiogroup" aria-label={t("models.local.title")} onKeyDown={radioKeys}>
          <button
            role="radio"
            aria-checked={provider.kind === "managed"}
            className={provider.kind === "managed" ? "chip active" : "chip"}
            onClick={() => changeKind("managed")}
          >
            {t("engine.kind.managed")}
          </button>
          <button
            role="radio"
            aria-checked={provider.kind === "local-openai"}
            className={provider.kind === "local-openai" ? "chip active" : "chip"}
            onClick={() => changeKind("local-openai")}
          >
            {t("engine.kind.external")}
          </button>
        </div>
        {provider.kind === "managed" ? (
          <>
            <ManagedModels config={config} setConfig={setConfig} live={live} />
            <ConnectionTest target="local" />
          </>
        ) : (
          <>
        <p className="muted small">{t("models.subtitle.local")}</p>
        <div className="row wrap">
          <span className="muted small">{t("models.detected")}:</span>
          {servers?.map((server) => (
            <button
              key={server.url}
              className={server.url === current?.url ? "chip active" : "chip"}
              onClick={() => chooseServer(server)}
            >
              {server.name} · {server.models.length} {t("models.detect.count")}
            </button>
          ))}
          <button className="chip" onClick={discover} disabled={!servers}>
            {t("models.detect")}
          </button>
        </div>
        {servers?.length === 0 && <p className="notice small">{t("models.detect.none")}</p>}
        {servers && servers.length > 0 && !current && !localModels && (
          <p className="muted small">{t("models.notresponding")}</p>
        )}
        <Field label={t("models.url")} hint={t("models.url.hint")}>
          <div className="row">
            <input
              value={provider.base_url}
              onChange={(e) => updateLocal({ base_url: e.target.value })}
              placeholder="http://192.168.1.20:11434/v1"
              spellCheck={false}
            />
            <button onClick={() => void findLocal()}>{t("models.load")}</button>
          </div>
        </Field>
        {isRemote(provider.base_url) && <p className="notice small">{t("models.remote.privacy")}</p>}
        <Field label={t("models.role.reasoning")}>
          <ModelPicker
            value={provider.model}
            models={shownModels}
            recommended={current?.recommended}
            onChange={(model) => updateLocal({ model })}
          />
        </Field>
        {shownModels?.length === 0 && <p className="muted">{t("models.none")}</p>}
        {localError && <p className="error-text">{localError}</p>}
        <ServerKey configured={Boolean(keys.server)} value={serverKey} onChange={setServerKey} onSaved={loadProviders} />
        {!keys.server && provider.key_host && provider.key_host !== serverHost(provider.base_url) && (
          <p className="small muted">{t("models.server.key.other").replace("{host}", provider.key_host)}</p>
        )}
        <ConnectionTest
          target="local"
          baseUrl={provider.base_url}
          model={provider.model}
          serverKey={serverKey}
          onModels={setLocalModels}
        />
        <Advanced>
          <Field label={t("models.fast")} hint={t("models.fast.hint")}>
            <ModelPicker
              value={provider.fast_model}
              models={shownModels}
              onChange={(fast_model) => updateLocal({ fast_model })}
            />
          </Field>
          <Field label={t("models.vision")} hint={t("models.vision.hint")}>
            <ModelPicker
              value={provider.vision_model}
              models={shownModels}
              onChange={(vision_model) => updateLocal({ vision_model })}
            />
          </Field>
            </Advanced>
          </>
        )}
      </Card>

      <GenerationCard config={config} setConfig={setConfig} saved={saved} />

      <h2 className="section-title">{t("models.cloud.title")}</h2>
      <div className="two-col">
        {CLOUDS.map(([id, label, link]) => (
          <CloudCard
            key={id}
            id={id}
            label={label}
            link={link}
            configured={keys[id]}
            config={config}
            setConfig={setConfig}
            onKey={loadProviders}
          />
        ))}
      </div>
      <SaveStatus saving={saving} saved={saved} error={error} />
    </>
  );
}
