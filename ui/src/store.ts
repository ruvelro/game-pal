import { useCallback, useEffect, useRef, useState } from "react";
import {
  api,
  connectEvents,
  type AppConfig,
  type BusMessage,
  type DownloadProgress,
  type Component,
  type EvidenceSnapshot,
  type FrameCaptured,
  type KnowledgeProgress,
  type AnswerUpdate,
  type ScreenDetected,
  type ScreenRead,
  type Status,
  type StatusEvent,
  type VoiceStateEvent,
  type WindowSeen,
} from "./api";

export interface LiveState {
  connected: boolean;
  statuses: Partial<Record<Component, StatusEvent>>;
  window: WindowSeen | null;
  frame: FrameCaptured | null;
  read: ScreenRead | null;
  screen: ScreenDetected | null;
  voice: VoiceStateEvent | null;
  speaking: boolean;
  answers: AnswerUpdate[];
  knowledge: Record<number, KnowledgeProgress>;
  evidence: EvidenceSnapshot | null;
  activity: number;
  downloads: Record<string, DownloadProgress>;
}

const initial: LiveState = {
  connected: false,
  statuses: {},
  window: null,
  frame: null,
  read: null,
  screen: null,
  voice: null,
  speaking: false,
  answers: [],
  knowledge: {},
  evidence: null,
  activity: 0,
  downloads: {},
};

// El daemon avisa por el WebSocket de cada cambio de configuración (los suyos y los de la GUI).
const configListeners = new Set<() => void>();

const MAX_ANSWERS = 6;

function reduce(state: LiveState, message: BusMessage): LiveState {
  switch (message.topic) {
    case "status": {
      const event = message.data as StatusEvent;
      return { ...state, statuses: { ...state.statuses, [event.component]: event } };
    }
    case "capture.window":
      return { ...state, window: message.data as WindowSeen };
    case "capture.frame":
      return { ...state, frame: message.data as FrameCaptured };
    case "perception.text":
      return { ...state, read: message.data as ScreenRead };
    case "perception.screen": {
      const screen = message.data as ScreenDetected;
      return { ...state, screen: screen.screen_id ? screen : null };
    }
    case "knowledge.progress": {
      const progress = message.data as KnowledgeProgress;
      // Los identificadores de fuente son de cada perfil: al cambiar de perfil, lo anterior ya no vale.
      const others = Object.values(state.knowledge).some((p) => p.profile !== progress.profile) ? {} : state.knowledge;
      return { ...state, knowledge: { ...others, [progress.source_id]: progress } };
    }
    case "evidence":
      return { ...state, evidence: (message.data as { snapshot: EvidenceSnapshot }).snapshot };
    case "download": {
      const progress = message.data as DownloadProgress;
      return { ...state, downloads: { ...state.downloads, [progress.item]: progress } };
    }
    case "activity":
      return { ...state, activity: state.activity + 1 };
    case "voice.state":
      return { ...state, voice: message.data as VoiceStateEvent };
    case "voice.speaking":
      return { ...state, speaking: Boolean((message.data as { speaking: boolean }).speaking) };
    case "assistant.answer": {
      const update = message.data as AnswerUpdate;
      const others = state.answers.filter((a) => a.id !== update.id);
      return { ...state, answers: [update, ...others].slice(0, MAX_ANSWERS) };
    }
    default:
      return state;
  }
}

export function useLive(): LiveState {
  const [state, setState] = useState(initial);
  useEffect(
    () =>
      connectEvents(
        (message) => {
          // No es estado de la vista: avisa a quien tenga la configuración cargada para que la recargue.
          if (message.topic === "config") configListeners.forEach((listener) => listener());
          else setState((current) => reduce(current, message));
        },
        (connected) => setState((current) => ({ ...current, connected })),
      ),
    [],
  );
  return state;
}

export function useStatus(intervalMs = 3000) {
  const [status, setStatus] = useState<Status | null>(null);
  const refresh = useCallback(async () => {
    try {
      setStatus(await api.get<Status>("/api/status"));
    } catch {
      /* el WebSocket ya refleja la desconexión */
    }
  }, []);
  useEffect(() => {
    void refresh();
    const id = window.setInterval(() => void refresh(), intervalMs);
    return () => window.clearInterval(id);
  }, [refresh, intervalMs]);
  return { status, refresh };
}

// Espera tras el último cambio antes de guardar: agrupa las teclas y el arrastre de los controles.
const AUTOSAVE_MS = 700;

type Json = unknown;
const isObject = (value: Json): value is Record<string, Json> =>
  typeof value === "object" && value !== null && !Array.isArray(value);
const same = (a: Json, b: Json) => JSON.stringify(a) === JSON.stringify(b);

/** JSON Merge Patch (RFC 7396) que lleva `base` a `next`: solo lo que ha cambiado. `undefined` si son iguales. */
export function mergePatch(base: Json, next: Json): Json | undefined {
  if (!isObject(base) || !isObject(next)) return same(base, next) ? undefined : next;
  const patch: Record<string, Json> = {};
  for (const key of Object.keys(base)) if (!(key in next)) patch[key] = null;
  for (const [key, value] of Object.entries(next)) {
    const part = key in base ? mergePatch(base[key], value) : value;
    if (part !== undefined) patch[key] = part;
  }
  return Object.keys(patch).length ? patch : undefined;
}

/**
 * Mezcla a tres bandas: lo del servidor (`remote`) manda salvo donde el jugador ha cambiado algo
 * respecto a `base` y aún no está guardado.
 */
export function merge3<T>(base: T, local: T, remote: T): T {
  if (same(base, local)) return remote;
  if (isObject(base) && isObject(local) && isObject(remote)) {
    const out: Record<string, Json> = {};
    for (const key of new Set([...Object.keys(local), ...Object.keys(remote)])) {
      const value = merge3(base[key], local[key], remote[key]);
      if (value !== undefined) out[key] = value;
    }
    return out as T;
  }
  return local;
}

/**
 * La configuración, que se guarda sola poco después de cada cambio hecho con `setConfig`.
 * `save` guarda al momento (para los botones que prueban algo y necesitan la configuración ya aplicada).
 *
 * Al servidor solo va lo que el jugador ha cambiado (PATCH): así no se pisa lo que el daemon detecta por su
 * cuenta (perfil del juego abierto, modelo, visión) ni lo que se cambia por otra vía (confiar en un plugin).
 */
export function useConfig() {
  const [config, setLocal] = useState<AppConfig | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [saved, setSaved] = useState(false);
  const [saving, setSaving] = useState(false);
  // Última configuración conocida del servidor y la que se ve en pantalla (con lo aún no guardado).
  const server = useRef<AppConfig | null>(null);
  const local = useRef<AppConfig | null>(null);
  const timer = useRef<number | undefined>(undefined);
  const savedTimer = useRef<number | undefined>(undefined);
  // Guardado en curso: los siguientes esperan a que acabe, nunca se solapan.
  const flight = useRef<Promise<boolean> | null>(null);
  const alive = useRef(true);

  const show = useCallback((next: AppConfig) => {
    local.current = next;
    if (alive.current) setLocal(next);
  }, []);

  const adopt = useCallback(
    (base: AppConfig | null, remote: AppConfig) => {
      const current = local.current;
      server.current = remote;
      show(base && current ? merge3(base, current, remote) : remote);
    },
    [show],
  );

  const reload = useCallback(async () => {
    try {
      const remote = await api.get<AppConfig>("/api/config");
      // Con un guardado en vuelo, su respuesta ya trae la configuración completa y más reciente.
      if (flight.current === null) adopt(server.current, remote);
    } catch (e) {
      if (alive.current) setError((e as Error).message);
    }
  }, [adopt]);

  const flush = useCallback((): Promise<boolean> => {
    window.clearTimeout(timer.current);
    if (flight.current) return flight.current.then(() => flush());
    const sent = local.current;
    const patch = sent && server.current ? mergePatch(server.current, sent) : undefined;
    if (!sent || patch === undefined) {
      // Nada pendiente: un error de un guardado anterior (algo no válido que ya se ha deshecho) deja de contar.
      if (sent && alive.current) setError(null);
      return Promise.resolve(true);
    }
    setError(null);
    setSaved(false);
    setSaving(true);
    const run = (async () => {
      try {
        const stored = await api.patch<AppConfig>("/api/config", patch);
        // Lo editado mientras se guardaba se conserva encima de lo que devuelve el servidor.
        flight.current = null;
        adopt(sent, stored);
        return true;
      } catch (e) {
        flight.current = null;
        if (alive.current) setError((e as Error).message);
        return false;
      }
    })();
    flight.current = run;
    return run.then(async (ok) => {
      const more = ok && local.current && server.current && mergePatch(server.current, local.current) !== undefined;
      if (more) return flush();
      if (alive.current) {
        setSaving(false);
        if (ok) {
          setSaved(true);
          window.clearTimeout(savedTimer.current);
          savedTimer.current = window.setTimeout(() => setSaved(false), 2000);
        }
      }
      return ok;
    });
  }, [adopt]);

  const save = useCallback(
    (next: AppConfig) => {
      show(next);
      return flush();
    },
    [show, flush],
  );

  const setConfig = useCallback(
    (next: AppConfig) => {
      show(next);
      window.clearTimeout(timer.current);
      timer.current = window.setTimeout(() => void flush(), AUTOSAVE_MS);
    },
    [show, flush],
  );

  useEffect(() => {
    alive.current = true;
    void reload();
    const onChange = () => void reload();
    configListeners.add(onChange);
    // Al cerrar la pestaña o salir de la página no se pierde lo último que se cambió.
    const leave = () => {
      window.clearTimeout(timer.current);
      const patch = local.current && server.current ? mergePatch(server.current, local.current) : undefined;
      if (patch === undefined || flight.current) return;
      api.patchOnLeave("/api/config", patch);
      server.current = local.current;
    };
    window.addEventListener("pagehide", leave);
    return () => {
      alive.current = false;
      configListeners.delete(onChange);
      window.removeEventListener("pagehide", leave);
      window.clearTimeout(savedTimer.current);
      if (flight.current) void flight.current.then(leave);
      else leave();
    };
  }, [reload]);

  /** Lo último que el servidor dio por bueno: sirve para deshacer algo escrito a medias que no es válido. */
  const stored = useCallback(() => server.current, []);

  return { config, setConfig, save, reload, stored, error, saved, saving };
}
