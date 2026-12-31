import { useEffect, useState } from "react";
import { api, type EvidenceFact, type EvidenceSnapshot, type StateView } from "../api";
import { Card } from "./ui";
import { t, uiLanguage, type Key } from "../i18n";

// Este panel no sabe de ningún juego: los grupos, su orden y cómo se escribe cada dato los declara el perfil
// (evidence.state). Lo que el perfil no agrupa se enseña igual, al final, con su nombre y su valor.

/** El texto en el idioma de la interfaz; si no lo hay, en inglés o en el primero que haya. */
function local(texts: Record<string, string> | undefined): string {
  if (!texts) return "";
  return texts[uiLanguage] ?? texts.en ?? Object.values(texts)[0] ?? "";
}

/** Un id o un valor del guardado con el texto que le da el perfil; si no le da ninguno, tal cual. */
function word(view: StateView | undefined, value: unknown): string {
  const text = value === null || value === undefined ? "" : String(value);
  return local(view?.words[text]) || text;
}

/**
 * Rellena la plantilla de un grupo con un dato. Admite {label}, {subject}, {value} y los detalles por su nombre;
 * {detalle>1} solo sale si pasa de 1, y lo que va entre corchetes se omite si le falta algún dato.
 */
export function fill(template: string, fact: EvidenceFact, view: StateView | undefined, names: Record<string, string>): string {
  const lookup = (name: string): string => {
    const [key = "", floor] = name.split(">");
    const raw =
      key === "label" ? (names[fact.label] ?? fact.label) : key === "subject" ? fact.subject : key === "value" ? fact.value : fact.details[key];
    if (raw === null || raw === undefined || raw === "") return "";
    if (floor !== undefined && !(Number(raw) > Number(floor))) return "";
    return key === "label" ? String(raw) : word(view, raw);
  };
  const place = (text: string): [string, boolean] => {
    let missing = false;
    const filled = text.replace(/\{([^{}]+)\}/g, (_, name: string) => {
      const value = lookup(name.trim());
      if (!value) missing = true;
      return value;
    });
    return [filled, missing];
  };
  const optional = template.replace(/\[([^\[\]]*)\]/g, (_, inner: string) => {
    const [filled, missing] = place(inner);
    return missing ? "" : filled;
  });
  return place(optional)[0].trim();
}

/** Sin plantilla: el nombre del dato y, si lo tiene, su valor. */
function plain(fact: EvidenceFact, view: StateView | undefined, names: Record<string, string>): string {
  const name = local(view?.words[fact.subject]) || names[fact.label] || fact.label;
  return fact.value ? `${name}: ${word(view, fact.value)}` : name;
}

function Origin({ origin }: { origin: EvidenceFact["origin"] }) {
  return <span className={`origin o-${origin}`}>{t(`state.origin.${origin}` as Key)}</span>;
}

/** Hora si el guardado es de hoy; fecha y hora si es de otro día. */
function savedAt(seconds: number): string {
  const date = new Date(seconds * 1000);
  const today = date.toDateString() === new Date().toDateString();
  return today
    ? `${t("state.saved")} ${date.toLocaleTimeString()}`
    : `${t("state.saved.on")} ${date.toLocaleString()}`;
}

/** El guardado puede nombrar las cosas en otro idioma: se piden traducidas al idioma del juego. */
function useLocalNames(evidence: EvidenceSnapshot | null): Record<string, string> {
  const [names, setNames] = useState<Record<string, string>>({});
  const items = evidence?.facts.filter((f) => f.kind === "item").map((f) => f.label).join("|") ?? "";
  useEffect(() => {
    if (!items) return;
    api
      .get<{ names: Record<string, string> }>("/api/evidence/names")
      .then((data) => setNames(data.names))
      .catch(() => undefined);
  }, [items]);
  return names;
}

export function GameState({ evidence }: { evidence: EvidenceSnapshot | null }) {
  const names = useLocalNames(evidence);
  if (!evidence || (!evidence.facts.length && !evidence.offers.length && !evidence.save.declared)) return null;
  const view = evidence.view;
  const groups = view?.groups ?? [];
  const summary = evidence.save.summary ?? {};
  const choices = (summary.choices ?? []).filter((c) => c.chosen);
  const show = (fact: EvidenceFact, format: Record<string, string> | undefined): string => {
    const template = local(format);
    return (template && fill(template, fact, view, names)) || plain(fact, view, names);
  };
  const lists = groups.map((group) => ({
    title: local(group.title),
    header: group.header,
    lines: evidence.facts.filter((f) => group.kinds.includes(f.kind)).map((f) => ({ fact: f, text: show(f, group.format) })),
  }));
  const grouped = new Set(groups.flatMap((group) => group.kinds));
  const rest = evidence.facts.filter((f) => !grouped.has(f.kind)).map((f) => ({ fact: f, text: show(f, undefined) }));
  if (rest.length) lists.push({ title: groups.length ? t("state.other") : "", header: false, lines: rest });
  const header = lists.filter((list) => list.header).flatMap((list) => list.lines.map((line) => line.text));
  // «En partida» o «En el hub» solo si el guardado lo dice.
  const phase = typeof summary.in_run === "boolean" ? t(summary.in_run ? "state.in_run" : "state.in_hub") : "";
  return (
    <Card title={t("state.title")}>
      {(evidence.save.declared || evidence.save.at) && (
        <p className="muted small">
          {evidence.save.at
            ? [...header, phase, savedAt(evidence.save.at)].filter(Boolean).join(" · ")
            : evidence.save.error || t("state.no_save")}
        </p>
      )}
      <div className="state-groups">
        {lists
          .filter((list) => !list.header && list.lines.length > 0)
          .map((list) => (
            <div key={list.title}>
              {list.title && <h3>{list.title}</h3>}
              <ul className="facts">
                {list.lines.map(({ fact, text }) => (
                  <li key={fact.key}>
                    <span>{text}</span>
                    <Origin origin={fact.origin} />
                  </li>
                ))}
              </ul>
            </div>
          ))}
      </div>
      {evidence.offers.length > 0 && (
        <p className="small">
          <span className="muted">{t("state.offers")}: </span>
          {evidence.offers.map((o) => o.label).join(" · ")}
        </p>
      )}
      {choices.length > 0 && (
        <p className="small">
          <span className="muted">
            {t("state.choices")} ({summary.choices_belong_to}):{" "}
          </span>
          {choices
            .slice(-10)
            .map((c) => c.label ?? c.chosen)
            .join(" → ")}
        </p>
      )}
    </Card>
  );
}
