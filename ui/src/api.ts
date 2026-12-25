// Cliente de la API local del daemon. El token llega en el fragmento de la URL y nunca se envía al servidor
// como parte de la dirección: se guarda en sessionStorage y se usa en la cabecera Authorization.

import { uiLanguage } from "./i18n";

const TOKEN_KEY = "gamepal.token";

function readToken(): string | null {
  const match = /(?:^|&)token=([^&]+)/.exec(window.location.hash.slice(1));
  if (match?.[1]) {
    sessionStorage.setItem(TOKEN_KEY, decodeURIComponent(match[1]));
    history.replaceState(null, "", window.location.pathname + window.location.search);
  }
  return sessionStorage.getItem(TOKEN_KEY);
}

export const token = readToken();

// El daemon cambia de token en cada arranque: una pestaña que quedó abierta con el anterior debe decirlo.
const unauthorizedListeners = new Set<() => void>();
let unauthorized = false;

function markUnauthorized() {
  if (unauthorized) return;
  unauthorized = true;
  sessionStorage.removeItem(TOKEN_KEY);
  unauthorizedListeners.forEach((listener) => listener());
}

export const isUnauthorized = () => unauthorized;

export function onUnauthorized(listener: () => void): () => void {
  unauthorizedListeners.add(listener);
  return () => void unauthorizedListeners.delete(listener);
}

/** El detalle de un error de la API como texto. Nunca se vuelca el valor enviado (puede ser una clave). */
function detailText(detail: unknown, fallback: string): string {
  if (typeof detail === "string" && detail) return detail;
  if (Array.isArray(detail)) {
    const lines = detail
      .map((item) => {
        if (typeof item === "string") return item;
        if (!item || typeof item !== "object") return "";
        const { loc, msg } = item as { loc?: unknown; msg?: unknown };
        const where = Array.isArray(loc) ? loc.filter((part) => part !== "body").join(".") : "";
        const what = typeof msg === "string" ? msg : "";
        return where && what ? `${where}: ${what}` : what || where;
      })
      .filter(Boolean);
    if (lines.length) return lines.join(" · ");
  }
  return fallback;
}

async function failure(response: Response): Promise<ApiError> {
  if (response.status === 401) markUnauthorized();
  let detail = response.statusText || `HTTP ${response.status}`;
  try {
    const data = (await response.json()) as { detail?: unknown };
    detail = detailText(data.detail, detail);
  } catch {
    /* sin cuerpo JSON */
  }
  return new ApiError(response.status, detail);
}

export class ApiError extends Error {
  constructor(
    public status: number,
    message: string,
  ) {
    super(message);
  }
}

/** Cabeceras de toda petición: el token y el idioma de la interfaz, para que el servidor escriba en él sus textos. */
function headers(json = false): Record<string, string> {
  return {
    Authorization: `Bearer ${token ?? ""}`,
    "Accept-Language": uiLanguage,
    ...(json ? { "Content-Type": "application/json" } : {}),
  };
}

async function request<T>(method: string, path: string, body?: unknown): Promise<T> {
  const response = await fetch(path, {
    method,
    headers: headers(body !== undefined),
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  if (!response.ok) throw await failure(response);
  const type = response.headers.get("content-type") ?? "";
  return (type.includes("application/json") ? response.json() : response.blob()) as Promise<T>;
}

export const api = {
  get: <T>(path: string) => request<T>("GET", path),
  post: <T>(path: string, body?: unknown) => request<T>("POST", path, body),
  put: <T>(path: string, body: unknown) => request<T>("PUT", path, body),
  delete: <T>(path: string) => request<T>("DELETE", path),
  patch: <T>(path: string, body: unknown) => request<T>("PATCH", path, body),
  /** Guardado de última hora al cerrar o cambiar de página: sigue en vuelo aunque la pestaña se cierre. */
  patchOnLeave: (path: string, body: unknown): void => {
    void fetch(path, {
      method: "PATCH",
      keepalive: true,
      headers: headers(true),
      body: JSON.stringify(body),
    }).catch(() => undefined);
  },
  del: <T>(path: string) => request<T>("DELETE", path),
  /** Un fichero que no es JSON (o que no debe leerse como tal), comprobando antes que la petición fue bien. */
  download: async (path: string): Promise<Blob> => {
    const response = await fetch(path, { headers: headers() });
    if (!response.ok) throw await failure(response);
    return response.blob();
  },
  upload: async <T>(path: string, files: File[]): Promise<T> => {
    const form = new FormData();
    files.forEach((file) => form.append("files", file));
    const response = await fetch(path, { method: "POST", headers: headers(), body: form });
    if (!response.ok) throw await failure(response);
    return (await response.json()) as T;
  },
};

/** Lo que admite el servidor como clave de API: sin espacios, comillas ni prefijos como «Bearer ». */
export const validKey = (key: string) => /^[A-Za-z0-9_\-.:]{8,400}$/.test(key.trim());

export interface EvidenceFact {
  key: string;
  kind: string;
  subject: string;
  label: string;
  value: string | null;
  rank: number;
  origin: "save" | "player" | "screen" | "offer";
  details: Record<string, string | number | boolean | null>;
  evidence: string;
}

/** Cómo enseña el perfil el estado de la partida: grupos, plantillas y textos por idioma. */
export interface StateView {
  groups: Array<{ title: Record<string, string>; kinds: string[]; format: Record<string, string>; header: boolean }>;
  words: Record<string, Record<string, string>>;
}

export interface EvidenceSnapshot {
  run: string | null;
  facts: EvidenceFact[];
  offers: EvidenceFact[];
  view?: StateView;
  save: {
    at: number | null;
    path: string | null;
    folder?: string | null;
    error?: string;
    reader?: boolean;
    declared?: boolean;
    untrusted?: { profile: string; digest: string } | null;
    summary: { choices?: Array<{ chosen: string | null; label: string | null; rarity: string | null }>; choices_belong_to?: string; in_run?: boolean; map?: string };
  };
}

export interface MemorySession {
  id: number;
  started_at: number;
  ended_at: number | null;
  summary: string | null;
  turns: number;
}

export interface MemoryInfo {
  enabled: boolean;
  current: number | null;
  sessions: MemorySession[];
  lessons: Array<{ id: number; text: string; created_at: number }>;
}

export interface KnowledgeSource {
  id: number;
  kind: "url" | "file";
  location: string;
  origin: "profile" | "user";
  options: { depth?: number; max_pages?: number | null };
  status: "pending" | "queued" | "running" | "ready" | "error";
  error: string;
  updated_at: number | null;
  pages: number;
  chunks: number;
}

export interface KnowledgeInfo {
  sources: KnowledgeSource[];
  stats: { pages: number; chunks: number };
  embeddings: "local" | "provider" | "none";
  embedder_error: string;
  refresh: string;
  current: number | null;
}

export interface KnowledgeProgress {
  /** Cuándo se emitió (segundos de época). */
  at?: number;
  profile: string;
  source_id: number;
  location: string;
  state: "queued" | "running" | "ready" | "error";
  pages: number;
  message: string;
}

export interface SearchHit {
  title: string;
  heading: string;
  text: string;
  url: string;
  score: number;
}

export type Component =
  | "capture"
  | "ocr"
  | "provider"
  | "profile"
  | "daemon"
  | "voice"
  | "overlay"
  | "hotkeys"
  | "knowledge"
  | "save"
  | "memory"
  | "runtime";
export type State = "idle" | "starting" | "running" | "paused" | "waiting" | "error" | "ready";

export interface StatusEvent {
  component: Component;
  state: State;
  detail: string;
  /** De 0 a 1 mientras se descarga algo. */
  progress?: number | null;
}

export interface TextLine {
  text: string;
  confidence: number;
  box: { x: number; y: number; width: number; height: number };
}

export interface ScreenRead {
  frame_id: number;
  backend: string;
  elapsed_ms: number;
  lines: TextLine[];
}

export interface WindowSeen {
  title: string | null;
  process: string | null;
  width: number;
  height: number;
  foreground: boolean;
}

export interface FrameCaptured {
  frame_id: number;
  width: number;
  height: number;
  distance: number;
  changed: boolean;
}

export interface VocabValue {
  id: string;
  name: string;
  seen: string;
}

export type FieldValue = string | VocabValue;

export interface ScreenDetected {
  screen_id: string | null;
  name: string;
  confidence: number;
  certain: boolean;
  complete: boolean;
  source: "signals" | "vision";
  data: Record<string, FieldValue | Array<Record<string, FieldValue>>>;
  frame_id: number;
}

export interface ProfileInfo {
  id: string;
  name: string;
  screens: Array<{ id: string; description: string }>;
  uses_game_text: boolean;
  install_dir: string | null;
  vocabulary: Record<string, number>;
  sources: Array<{ set: string; origin: string; entries: number }>;
  warnings: string[];
}

export interface ProfileTest {
  screen: string | null;
  confidence: number;
  certain: boolean;
  complete: boolean;
  data: ScreenDetected["data"];
  lines: number;
  candidates: Array<{
    id: string;
    description: string;
    matched: boolean;
    score: number;
    evidence: string[];
    failed: string[];
  }>;
}

export interface BusMessage {
  topic: string;
  data: unknown;
}

export interface AppConfig {
  version: number;
  setup_completed: boolean;
  hardware_tier: number | null;
  runtime: { variant: string; context: number; models_max: number };
  profile: string;
  auto_detect_game: boolean;
  window_title: string | null;
  game_dirs: Record<string, string>;
  save_dirs: Record<string, string>;
  trusted_plugins: Record<string, string>;
  memory: {
    enabled: boolean;
    sessions_in_context: number;
    /** Escribir en el registro el texto de preguntas, respuestas y lo que oye el micrófono. */
    log_conversations: boolean;
  };
  game_language: string;
  output_language: string;
  capture: {
    idle_fps: number;
    active_fps: number;
    change_threshold: number;
    settle_frames: number;
    max_width: number;
    require_foreground: boolean;
  };
  ocr: { backend: "rapidocr" | "apple-vision" | "windows-ocr" | "none"; min_confidence: number };
  provider: {
    kind: "local-openai" | "managed";
    base_url: string;
    model: string;
    vision_model: string;
    fast_model: string;
    timeout_seconds: number;
    /** Servidor (nombre y puerto) para el que se guardó la clave: no se envía a ningún otro. */
    key_host: string;
    /** Si el modelo que razona ve imágenes, game-pal lo usa también para mirar la pantalla. */
    auto_vision: boolean;
  };
  cloud: Record<"openai" | "anthropic" | "openrouter", { model: string; fast_model: string; vision_model: string }> & {
    allow_images: boolean;
  };
  routing: Record<
    "reasoning" | "fast" | "vision",
    { provider: "local" | "openai" | "anthropic" | "openrouter"; fallback: "none" | "local" | "openai" | "anthropic" | "openrouter" }
  >;
  generation: { answer_tokens: number; thinking: boolean; thinking_tokens: number; look: "auto" | "always" | "asked" };
  voice: VoiceConfig;
  output: OutputConfig;
  knowledge: {
    embeddings: "local" | "provider" | "none";
    provider_model: string;
    max_pages: number;
    rate_per_second: number;
    top_k: number;
    auto_refresh: boolean;
    rewrite_queries: boolean;
    /** Buscar fichas al momento en la wiki del perfil: solo los perfiles incluidos, todos o ninguno. */
    wiki_lookup: "bundled" | "all" | "off";
  };
  gui: { port: number; open_browser: boolean };
}

export type OutputKind = "overlay" | "text" | "voice";

export interface VoiceConfig {
  enabled: boolean;
  input_device: string;
  language: string;
  wake: { enabled: boolean; phrases: string[]; listen_seconds: number };
  push_to_talk: { enabled: boolean; key: string; gamepad_button: string; mode: "hold" | "toggle" };
  stt: { backend: "faster-whisper" | "local-openai"; model: string; wake_model: string; base_url: string };
  tts: { backend: "piper" | "system" | "none"; voice: string; volume: number; rate: number };
  stop_phrases: string[];
  vad_threshold: number;
  /** Segundos que sigue escuchando tras responder, sin frase clave. 0 lo desactiva. */
  follow_up_seconds: number;
}

export interface OutputConfig {
  answers: OutputKind[];
  overlay: {
    enabled: boolean;
    corner: "top-left" | "top-right" | "bottom-left" | "bottom-right";
    width: number;
    opacity: number;
    font_scale: number;
    linger_seconds: number;
    chat_key: string;
  };
  proactive: { enabled: boolean; mute_key: string; min_interval_seconds: number };
}

export interface VoiceStateEvent {
  state: "off" | "idle" | "armed" | "recording" | "transcribing" | "error";
  detail: string;
}

export interface AnswerUpdate {
  id: string;
  kind: "question" | "proactive";
  title: string;
  delta: string;
  text: string;
  done: boolean;
  error: string;
  outputs: OutputKind[];
  route: "quick" | "reasoned" | "task";
  model: string;
  sources: Array<{ n: string; title: string; url: string }>;
}

export interface Devices {
  inputs: string[];
  outputs: string[];
  gamepads: string[];
  last_button: string | null;
  /** Cuándo se pulsó (segundos de época): distingue una pulsación nueva del mismo botón. */
  last_button_at?: number | null;
  gamepad_error: string | null;
  voices: Record<string, string>;
  proactive_muted: boolean;
  error?: string;
}

export interface Status {
  version: string;
  paused: boolean;
  profile: { id: string; name: string } | null;
  /** A qué se juega, tenga perfil o no, y cuánto sabe game-pal de ese juego (0-3). */
  game: { name: string | null; level: number };
  capture_backend: string | null;
  ocr_backend: string | null;
  errors: Record<string, string>;
  events: BusMessage[];
}

export interface ProfileSummary {
  id: string;
  name: string;
  description: string;
  bundled: boolean;
  verified: boolean;
  level: number;
  screens: number;
  sources: number;
}

export interface SetupCheck {
  id: string;
  title: string;
  state: "ok" | "warn" | "error" | "off";
  detail: string;
  fix: string;
  command: string;
  settings: string;
  required: boolean;
}

export interface SetupInfo {
  ready: boolean;
  checks: SetupCheck[];
  notes: string[];
}

export interface LocalServer {
  name: string;
  url: string;
  models: string[];
  recommended: string | null;
}

export type ConnectionStepId = "address" | "connect" | "server" | "model" | "reply";

export interface ConnectionStep {
  id: ConnectionStepId;
  ok: boolean;
  detail: string;
  fix: string;
  ms: number | null;
}

export interface ConnectionReport {
  ok: boolean;
  target: string;
  model: string;
  models: string[];
  steps: ConnectionStep[];
}

/** Una ventana abierta que es, o podría ser, un juego. `window`: solo se propone, lo confirma el jugador. */
export interface OpenGame {
  kind: "profile" | "library" | "known" | "window";
  name: string;
  level: number;
  /** Falso si el perfil aún no se ha comprobado jugando. */
  verified: boolean;
  profile: string | null;
  game: string | null;
  window: number;
  title: string;
  process: string;
  active: boolean;
}

/** Una wiki del juego, o su artículo en Wikipedia, que se propone al jugador. */
export interface WikiCandidate {
  kind: "wiki" | "article";
  name: string;
  url: string;
  language: string;
  articles: number;
  host: string;
}

export interface SaveLocations {
  page: string | null;
  url: string | null;
  paths: Array<{ system: string; path: string }>;
}

export interface GamesInfo {
  active: {
    key: string;
    name: string | null;
    profile: string | null;
    game: string | null;
    source: string | null;
    level: number;
    verified: boolean;
    /** Wikis aceptadas para este juego; `lookup`: si se buscan fichas en ella con la configuración actual. */
    wikis: Array<{ api: string; name: string; url: string; language: string; lookup: boolean }>;
  };
  known: Array<{ id: string; name: string; source: "steam" | "window" | "manual" }>;
  open: OpenGame[];
  /** Lo guardado antes sin saber de qué juego era; solo cuenta con un juego sin perfil en uso. */
  unassigned: { sources: number; sessions: number; lessons: number };
}

export interface WindowSummary {
  title: string;
  process: string;
  width: number;
  height: number;
}

export interface AskResult {
  text: string;
  model: string;
  elapsed_ms: number;
  usage: { input: number | null; output: number | null };
}

// Si el servidor acepta el socket pero no manda nada (no hay eventos que repetir), se da por conectado.
const WS_SETTLE_MS = 1500;
// Cierre por política: token caducado u origen no admitido. Reintentar no lo arregla.
const WS_POLICY = 1008;

export function connectEvents(onMessage: (message: BusMessage) => void, onState: (open: boolean) => void) {
  let socket: WebSocket | null = null;
  let closed = false;
  let retry = 500;
  let timer: number | undefined;
  let settle: number | undefined;

  const open = () => {
    if (closed) return;
    const scheme = window.location.protocol === "https:" ? "wss" : "ws";
    const current = new WebSocket(`${scheme}://${window.location.host}/api/events`);
    socket = current;
    let live = false;
    // «Conectado» solo cuando el servidor ha aceptado el token: abrir el socket no lo garantiza.
    const accepted = () => {
      if (live || closed) return;
      live = true;
      retry = 500;
      onState(true);
    };
    current.onopen = () => {
      current.send(JSON.stringify({ token }));
      settle = window.setTimeout(accepted, WS_SETTLE_MS);
    };
    current.onmessage = (event) => {
      accepted();
      onMessage(JSON.parse(String(event.data)) as BusMessage);
    };
    current.onclose = (event) => {
      window.clearTimeout(settle);
      onState(false);
      if (closed) return;
      const again = () => {
        if (closed) return;
        retry = Math.min(retry * 2, 8000);
        timer = window.setTimeout(open, retry);
      };
      if (event.code === WS_POLICY && !live) {
        // Se confirma con una petición normal: un 401 enseña el aviso de sesión caducada y deja de reintentar.
        void request("GET", "/api/status")
          .catch(() => undefined)
          .finally(again);
        return;
      }
      again();
    };
  };
  const stop = onUnauthorized(() => {
    closed = true;
    window.clearTimeout(timer);
    socket?.close();
  });
  open();
  return () => {
    closed = true;
    stop();
    window.clearTimeout(timer);
    window.clearTimeout(settle);
    socket?.close();
  };
}

export interface Hardware {
  os: "windows" | "macos" | "linux";
  arch: "x64" | "arm64";
  cpu: string;
  cores: number;
  ram_gb: number;
  gpus: Array<{ name: string; vendor: string; vram_gb: number | null; integrated: boolean }>;
  unified: boolean;
  model_memory_gb: number;
  tier: number;
  reason: string;
}

export interface CatalogModel {
  id: string;
  name: string;
  license: string;
  roles: Array<"reasoning" | "fast" | "vision">;
  size: number;
  vision: boolean;
  description: string;
  installed: boolean;
}

export interface TierPreset {
  tier: number;
  reasoning: string;
  fast: string;
  vision: string;
  stt: string;
  context: number;
  models_max: number;
}

export interface DownloadProgress {
  /** Cuándo se emitió (segundos de época); falta en lo que informa /api/engine. */
  at?: number;
  item: string;
  label: string;
  received: number;
  total: number;
  state: "queued" | "running" | "verifying" | "done" | "error" | "cancelled";
  error: string;
}

export interface EngineStatus {
  state: "missing" | "stopped" | "starting" | "running" | "error";
  detail: string;
  port: number | null;
  tag: string;
  variant: string | null;
  variants: string[];
  installed: boolean;
  runtime_size: number;
  models: CatalogModel[];
  running_models: string[];
  tiers: TierPreset[];
  downloads: DownloadProgress[];
  busy: boolean;
  /** Cuándo se pidió este estado (lo pone la GUI): lo anterior a eso que llegó en vivo ya está superado. */
  loaded_at?: number;
}

export const formatBytes = (bytes: number) =>
  bytes >= 1e9 ? `${(bytes / 1e9).toFixed(1)} GB` : `${Math.max(1, Math.round(bytes / 1e6))} MB`;

/** Si la dirección apunta a otro equipo: lo que preguntes y lo que se lee en pantalla viaja hasta él. */
export function isRemote(url: string): boolean {
  try {
    const host = new URL(url).hostname.replace(/^\[|\]$/g, "");
    return !["localhost", "127.0.0.1", "::1"].includes(host) && !host.startsWith("127.");
  } catch {
    return false;
  }
}
