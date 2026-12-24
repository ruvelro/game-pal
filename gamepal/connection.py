"""Prueba de conexión con un modelo, esté donde esté: paso a paso y con qué hacer si algo falla.

La usa el botón «Probar conexión» de la GUI. No guarda nada: prueba lo que el jugador tiene escrito.
"""

from __future__ import annotations

import time
from typing import Literal

from pydantic import BaseModel, Field

from gamepal.checks import server_reply
from gamepal.providers.base import Message, Provider, ProviderError
from gamepal.texts import tr

StepId = Literal["address", "connect", "server", "model", "reply"]

PROMPT = "Responde solo con la palabra OK."
REPLY_TOKENS = 16


def reply_timeout_note() -> str:
    """Para el primer uso: un modelo grande puede tardar en cargarse."""
    return tr(
        "Si es la primera vez, el modelo puede tardar en cargarse: vuelve a probar en un momento.",
        "If this is the first time, the model may take a while to load: try again in a moment.",
    )


class Step(BaseModel):
    id: StepId
    ok: bool
    detail: str
    fix: str = ""
    ms: int | None = None


class ConnectionReport(BaseModel):
    ok: bool = False
    target: str
    model: str = ""
    models: list[str] = Field(default_factory=list)
    steps: list[Step] = Field(default_factory=list)

    def add(self, step: Step) -> bool:
        self.steps.append(step)
        return step.ok


def address_failed(target: str, error: str) -> ConnectionReport:
    report = ConnectionReport(target=target)
    fix = tr(
        "Corrige la dirección; por ejemplo http://192.168.1.20:11434/v1.",
        "Fix the address; for example http://192.168.1.20:11434/v1.",
    )
    report.add(Step(id="address", ok=False, detail=error, fix=fix))
    return report


def _elapsed(started: float) -> int:
    return round((time.perf_counter() - started) * 1000)


async def check_connection(
    provider: Provider, target: str, model: str, *, remote_hint: bool = False
) -> ConnectionReport:
    """Conecta, pide la lista de modelos, comprueba el elegido y le hace una pregunta mínima."""
    report = ConnectionReport(target=target, model=model)
    answering = tr("El servidor contesta", "The server answers")
    pick_one = tr("Elige uno de la lista.", "Pick one from the list.")
    started = time.perf_counter()
    try:
        caps = await provider.capabilities()
    except ProviderError as exc:
        reply = server_reply(str(exc))
        if reply is None:
            fix = (
                tr(
                    "Comprueba que ese equipo está encendido y en tu red, que el servidor acepta conexiones de otros "
                    "equipos (Ollama: OLLAMA_HOST=0.0.0.0; LM Studio: «Serve on Local Network») y que el cortafuegos "
                    "deja pasar el puerto.",
                    "Check that that computer is on and on your network, that the server accepts connections from "
                    "other computers (Ollama: OLLAMA_HOST=0.0.0.0; LM Studio: “Serve on Local Network”) and that "
                    "the firewall lets the port through.",
                )
                if remote_hint
                else tr(
                    "Comprueba que el servidor está abierto y que la dirección y el puerto son los suyos.",
                    "Check that the server is open and that the address and port are its own.",
                )
            )
            # «No se pudo contactar con local: ConnectError» → lo técnico, entre paréntesis.
            cause = str(exc).split(": ", 1)[-1]
            detail = tr(f"Nadie responde en esa dirección ({cause})", f"Nobody answers at that address ({cause})")
            report.add(Step(id="connect", ok=False, detail=detail, fix=fix, ms=_elapsed(started)))
            return report
        status, message = reply
        report.add(Step(id="connect", ok=True, detail=answering, ms=_elapsed(started)))
        if status in (401, 403):
            fix = tr(
                "Escribe la clave que te pide el servidor (o la de tu cuenta, en la nube) y vuelve a probar.",
                "Type the key the server asks for (or your account's, in the cloud) and try again.",
            )
        else:
            fix = tr(
                "Si tu servidor usa los modelos de otro equipo, comprueba que ese equipo está encendido y "
                "conectado. Si no, puede que en esa dirección haya otro programa.",
                "If your server uses another computer's models, check that that computer is on and connected. "
                "Otherwise there may be another program at that address.",
            )
        report.add(Step(id="server", ok=False, detail=f"Error {status}: {message}", fix=fix))
        return report
    report.add(Step(id="connect", ok=True, detail=answering, ms=_elapsed(started)))
    report.models = list(caps.models)
    shown = ", ".join(caps.models[:4]) + ("…" if len(caps.models) > 4 else "")
    report.add(
        Step(
            id="server",
            ok=True,
            detail=tr(f"{len(caps.models)} modelos: {shown}", f"{len(caps.models)} models: {shown}")
            if caps.models
            else tr("No da la lista de modelos", "It does not give the list of models"),
        )
    )

    if not model:
        report.add(Step(id="model", ok=False, detail=tr("Falta elegir el modelo", "No model picked"), fix=pick_one))
        return report
    if caps.models and model not in caps.models:
        report.add(
            Step(
                id="model",
                ok=False,
                detail=tr(f"El servidor no tiene «{model}»", f"The server does not have “{model}”"),
                fix=pick_one,
            )
        )
        return report
    report.add(Step(id="model", ok=True, detail=model))

    started = time.perf_counter()
    try:
        result = await provider.chat([Message("user", PROMPT)], model=model, max_tokens=REPLY_TOKENS)
    except ProviderError as exc:
        report.add(Step(id="reply", ok=False, detail=str(exc), fix=reply_timeout_note(), ms=_elapsed(started)))
        return report
    text = result.text.strip().splitlines()[0][:80] if result.text.strip() else tr("(vacía)", "(empty)")
    report.add(Step(id="reply", ok=True, detail=f"«{text}»", ms=_elapsed(started)))
    report.ok = True
    return report
