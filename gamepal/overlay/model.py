"""Lógica del overlay, independiente de cómo se dibuje: qué se muestra, dónde y hasta cuándo."""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any

MARGIN = 18
MAX_BODY_CHARS = 700

STATUS_TEXT = {
    "es": {"armed": "Te escucho…", "recording": "Grabando…", "transcribing": "Entendiendo…", "thinking": "Pensando…"},
    "en": {"armed": "Listening…", "recording": "Recording…", "transcribing": "Transcribing…", "thinking": "Thinking…"},
}
CHAT_TEXT = {
    "es": {
        "placeholder": "Pregunta a tu compañero…",
        "hint": "Intro envía · Esc cierra",
        "empty": "Escribe tu pregunta.",
    },
    "en": {"placeholder": "Ask your pal…", "hint": "Enter sends · Esc closes", "empty": "Type your question."},
}
# Lo que se guarda del chat: las últimas preguntas y avisos, para no llenar la pantalla.
CHAT_HISTORY = 12
CHAT_WIDTH = 560


# Clase de ventana (WM_CLASS) del overlay en X11: la captura la usa para borrar estas ventanas de lo que lee.
OVERLAY_CLASS = "GamepalOverlay"


@dataclass(frozen=True, slots=True)
class Rect:
    left: int
    top: int
    width: int
    height: int


@dataclass(frozen=True, slots=True)
class View:
    """Lo que hay que dibujar. Coordenadas con origen arriba a la izquierda, como las de la captura."""

    title: str
    body: str
    status: str
    x: int
    y: int
    width: int
    anchor_bottom: bool
    opacity: float
    font_scale: float
    error: bool = False


@dataclass(frozen=True, slots=True)
class ChatEntry:
    kind: str  # «question» o «proactive»
    question: str
    answer: str
    error: bool = False
    done: bool = True


@dataclass(frozen=True, slots=True)
class ChatView:
    """El chat sobre el juego: historial, campo para escribir y dónde va. Origen arriba a la izquierda."""

    entries: tuple[ChatEntry, ...]
    status: str
    placeholder: str
    hint: str
    empty: str
    x: int
    y: int
    width: int
    height: int
    opacity: float
    font_scale: float


@dataclass
class Card:
    id: str
    title: str
    text: str = ""
    done: bool = False
    error: str = ""
    done_at: float = 0.0


@dataclass
class OverlayModel:
    corner: str = "top-right"
    width: int = 420
    opacity: float = 0.92
    font_scale: float = 1.0
    linger: float = 12.0
    language: str = "es"
    game: Rect | None = None
    # Zona útil de la pantalla principal (sin barra de menús ni Dock). El backend la dice al arrancar;
    # 1920×1080 es solo el valor por si no sabe.
    screen: Rect = field(default_factory=lambda: Rect(0, 0, 1920, 1080))
    card: Card | None = None
    voice: str = "idle"
    # Mientras habla, la tarjeta no se va: con respuestas largas, el texto acababa antes que la voz.
    speaking: bool = False
    spoke_until: float = 0.0
    chat_open: bool = False
    chat: list[ChatEntry] = field(default_factory=list)
    _chat_ids: list[str] = field(default_factory=list)

    def configure(self, config: dict[str, Any]) -> None:
        overlay = config.get("output", {}).get("overlay", {})
        self.corner = overlay.get("corner", self.corner)
        self.width = int(overlay.get("width", self.width))
        self.opacity = float(overlay.get("opacity", self.opacity))
        self.font_scale = float(overlay.get("font_scale", self.font_scale))
        self.linger = float(overlay.get("linger_seconds", self.linger))
        self.language = "es" if str(config.get("output_language", "es")).startswith("es") else "en"

    def handle(self, message: dict[str, Any], now: float | None = None) -> None:
        now = time.monotonic() if now is None else now
        topic, data = message.get("topic"), message.get("data") or {}
        if topic == "capture.window" and data.get("width"):
            self.game = Rect(int(data.get("left", 0)), int(data.get("top", 0)), int(data["width"]), int(data["height"]))
        elif topic == "voice.state":
            self.voice = str(data.get("state", "idle"))
        elif topic == "voice.speaking":
            self.speaking = bool(data.get("speaking"))
            if not self.speaking:
                self.spoke_until = now
        elif topic == "overlay.chat":
            wanted = data.get("open")
            self.chat_open = (not self.chat_open) if wanted is None else bool(wanted)
        if topic == "assistant.answer":
            self._remember(data)
        if topic == "assistant.answer" and "overlay" in (data.get("outputs") or []):
            if self.card is None or self.card.id != data.get("id"):
                self.card = Card(str(data.get("id")), str(data.get("title", "")))
            card = self.card
            card.text = str(data.get("text") or card.text)
            card.error = "" if data.get("error") == "cancelada" else str(data.get("error") or "")
            if data.get("done"):
                card.done, card.done_at = True, now
                if data.get("error") == "cancelada":
                    self.card = None
        elif topic == "voice.stopped" and self.card is not None:
            self.card = None

    def _remember(self, data: dict[str, Any]) -> None:
        """Toda pregunta y aviso va al historial del chat, aunque no se muestre en la tarjeta."""
        answer_id = str(data.get("id", ""))
        if not answer_id or answer_id == "overlay-test":
            return
        error = "" if data.get("error") == "cancelada" else str(data.get("error") or "")
        entry = ChatEntry(
            kind=str(data.get("kind", "question")),
            question=str(data.get("title", "")),
            answer=error or str(data.get("text") or ""),
            error=bool(error),
            done=bool(data.get("done")),
        )
        if answer_id in self._chat_ids:
            index = self._chat_ids.index(answer_id)
            previous = self.chat[index]
            # Mientras llega, el texto crece; un mensaje sin texto no borra lo que ya había.
            if not entry.answer and previous.answer:
                entry = ChatEntry(entry.kind, entry.question, previous.answer, previous.error, entry.done)
            self.chat[index] = entry
        else:
            self.chat.append(entry)
            self._chat_ids.append(answer_id)
            del self.chat[:-CHAT_HISTORY], self._chat_ids[:-CHAT_HISTORY]

    def chat_view(self) -> ChatView | None:
        if not self.chat_open:
            return None
        texts = CHAT_TEXT[self.language]
        area = self.game or self.screen
        screen = self.screen
        width = min(CHAT_WIDTH, max(260, area.width - 2 * MARGIN), screen.width - 2 * MARGIN)
        height = max(220, min(640, int(area.height * 0.6), screen.height - 2 * MARGIN))
        right = self.corner.endswith("right")
        bottom = self.corner.startswith("bottom")
        x = area.left + area.width - width - MARGIN if right else area.left + MARGIN
        y = area.top + area.height - height - MARGIN if bottom else area.top + MARGIN
        x = max(screen.left + MARGIN, min(x, screen.left + screen.width - width - MARGIN))
        y = max(screen.top + MARGIN, min(y, screen.top + screen.height - height - MARGIN))
        status = STATUS_TEXT[self.language].get(self.voice, "")
        if any(not entry.done and not entry.answer for entry in self.chat):
            status = STATUS_TEXT[self.language]["thinking"]
        return ChatView(
            entries=tuple(self.chat),
            status=status,
            placeholder=texts["placeholder"],
            hint=texts["hint"],
            empty=texts["empty"],
            x=x,
            y=y,
            width=width,
            height=height,
            opacity=max(self.opacity, 0.9),
            font_scale=self.font_scale,
        )

    def view(self, now: float | None = None) -> View | None:
        now = time.monotonic() if now is None else now
        if self.chat_open:
            # Con el chat abierto, la respuesta ya se ve en él: la tarjeta sobraría.
            return None
        card = self.card
        expired = card is not None and card.done and now - max(card.done_at, self.spoke_until) > self.linger
        if expired and not self.speaking:
            self.card = card = None
        status = STATUS_TEXT[self.language].get(self.voice, "")
        if card is not None and not card.text and not card.error and not card.done:
            status = STATUS_TEXT[self.language]["thinking"]
        if card is None and not status:
            return None
        body = card.error if card is not None and card.error else (card.text if card else "")
        if len(body) > MAX_BODY_CHARS:
            # Mientras llega se muestra el final; las respuestas largas no caben sobre el juego.
            streaming = card is not None and not card.done
            body = ("…" + body[-MAX_BODY_CHARS:]) if streaming else body[:MAX_BODY_CHARS] + "…"
        area = self.game or self.screen
        width = min(self.width, max(200, area.width - 2 * MARGIN))
        right = self.corner.endswith("right")
        bottom = self.corner.startswith("bottom")
        x = area.left + area.width - width - MARGIN if right else area.left + MARGIN
        y = area.top + area.height - MARGIN if bottom else area.top + MARGIN
        # La ventana del juego puede asomar fuera de la pantalla: la tarjeta, nunca.
        screen = self.screen
        width = min(width, max(200, screen.width - 2 * MARGIN))
        x = max(screen.left + MARGIN, min(x, screen.left + screen.width - width - MARGIN))
        y = max(screen.top + MARGIN, min(y, screen.top + screen.height - MARGIN))
        return View(
            title=(card.title if card else "")[:90],
            body=body.strip(),
            status=status,
            x=x,
            y=y,
            width=width,
            anchor_bottom=bottom,
            opacity=self.opacity,
            font_scale=self.font_scale,
            error=bool(card and card.error),
        )
