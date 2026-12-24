"""Captura en Linux sobre X11 (incluido XWayland).

Wayland puro no permite a una aplicación leer otras ventanas sin el portal de escritorio;
ese backend llegará después. Mientras tanto se informa con un error claro.
"""

from __future__ import annotations

import os
import threading
import time
from pathlib import Path
from typing import Any

import numpy as np

from gamepal.capture.base import CaptureUnavailableError, RGBImage, WindowInfo
from gamepal.overlay.model import OVERLAY_CLASS
from gamepal.texts import tr

# En X11 no hay forma de excluir una ventana de la captura, así que las del overlay se buscan por su clase
# y se borran de la imagen. Sin esto, game-pal leería sus propias respuestas.
OVERLAY_RESCAN_S = 30.0
OVERLAY_SEARCH_S = 3.0

Box = tuple[int, int, int, int]


def blank(image: RGBImage, left: int, top: int, boxes: list[Box]) -> None:
    """Pone en negro las zonas de la imagen (capturada en left, top) que tapan esos rectángulos de pantalla."""
    height, width = image.shape[:2]
    for x, y, w, h in boxes:
        x0, y0 = max(0, x - left), max(0, y - top)
        x1, y1 = min(width, x - left + w), min(height, y - top + h)
        if x1 > x0 and y1 > y0:
            image[y0:y1, x0:x1] = 0


class X11Capture:
    name = "x11"

    def __init__(self) -> None:
        if not os.environ.get("DISPLAY"):
            if os.environ.get("WAYLAND_DISPLAY"):
                raise CaptureUnavailableError(
                    tr(
                        "Sesión Wayland sin XWayland: la captura por portal aún no está disponible. "
                        "Inicia sesión en X11 o activa XWayland.",
                        "Wayland session without XWayland: capture through the portal is not available yet. "
                        "Log in to X11 or turn on XWayland.",
                    )
                )
            raise CaptureUnavailableError(
                tr("No hay servidor gráfico (DISPLAY vacío)", "There is no display server (DISPLAY is empty)")
            )
        try:
            from Xlib import X, display
        except ImportError as exc:  # pragma: no cover
            raise CaptureUnavailableError(tr("Falta python-xlib", "python-xlib is missing")) from exc
        self._x = X
        self._display: Any = display.Display()
        self._root: Any = self._display.screen().root
        self._atoms = {
            name: self._display.intern_atom(name)
            for name in ("_NET_CLIENT_LIST_STACKING", "_NET_ACTIVE_WINDOW", "_NET_WM_NAME", "_NET_WM_PID")
        }
        self._lock = threading.Lock()
        self._local = threading.local()
        self._overlay: list[Any] = []
        self._overlay_at = 0.0

    def _mss(self) -> Any:
        instance = getattr(self._local, "mss", None)
        if instance is None:
            import mss

            instance = mss.mss()
            self._local.mss = instance
        return instance

    def _prop(self, window: Any, name: str) -> Any:
        prop = window.get_full_property(self._atoms[name], self._x.AnyPropertyType)
        return prop.value if prop else None

    def _title(self, window: Any) -> str:
        value = self._prop(window, "_NET_WM_NAME")
        if isinstance(value, bytes):
            return value.decode("utf-8", "replace")
        name = window.get_wm_name()
        return name if isinstance(name, str) else ""

    def list_windows(self) -> list[WindowInfo]:
        with self._lock:
            ids = self._prop(self._root, "_NET_CLIENT_LIST_STACKING")
            if ids is None:
                raise CaptureUnavailableError(
                    tr(
                        "El gestor de ventanas no expone _NET_CLIENT_LIST_STACKING",
                        "The window manager does not expose _NET_CLIENT_LIST_STACKING",
                    )
                )
            result: list[WindowInfo] = []
            for wid in reversed(list(ids)):  # la lista va de atrás a delante
                window = self._display.create_resource_object("window", wid)
                try:
                    geometry = window.get_geometry()
                    origin = window.translate_coords(self._root, 0, 0)
                    pid_value = self._prop(window, "_NET_WM_PID")
                except Exception:  # noqa: S112 - la ventana pudo cerrarse durante la consulta
                    continue
                pid = int(pid_value[0]) if pid_value is not None and len(pid_value) else 0
                result.append(
                    WindowInfo(
                        id=int(wid),
                        title=self._title(window),
                        process=_process_name(pid),
                        pid=pid,
                        width=int(geometry.width),
                        height=int(geometry.height),
                        left=-int(origin.x),
                        top=-int(origin.y),
                    )
                )
            return result

    def foreground_pid(self) -> int | None:
        with self._lock:
            active = self._prop(self._root, "_NET_ACTIVE_WINDOW")
            if active is None or not len(active) or not active[0]:
                return None
            window = self._display.create_resource_object("window", int(active[0]))
            try:
                pid_value = self._prop(window, "_NET_WM_PID")
            except Exception:
                return None
            return int(pid_value[0]) if pid_value is not None and len(pid_value) else None

    def _find_overlay(self) -> list[Any]:
        """Las ventanas del overlay: hijas de la raíz (o de un marco del gestor de ventanas) con su clase."""
        found: list[Any] = []

        def visit(window: Any, depth: int) -> None:
            try:
                names = window.get_wm_class() or ()
                if any(str(name).lower() == OVERLAY_CLASS.lower() for name in names):
                    found.append(window)
                elif depth < 2:
                    for child in window.query_tree().children:
                        visit(child, depth + 1)
            except Exception:  # noqa: S110 - la ventana pudo cerrarse durante la consulta
                pass

        visit(self._root, -1)
        return found

    def overlay_boxes(self) -> list[Box]:
        """Dónde están en pantalla las ventanas visibles del overlay."""
        with self._lock:
            now = time.monotonic()
            if now - self._overlay_at > (OVERLAY_RESCAN_S if self._overlay else OVERLAY_SEARCH_S):
                self._overlay, self._overlay_at = self._find_overlay(), now
            boxes: list[Box] = []
            for window in list(self._overlay):
                try:
                    if window.get_attributes().map_state != self._x.IsViewable:
                        continue
                    geometry = window.get_geometry()
                    origin = window.translate_coords(self._root, 0, 0)
                except Exception:
                    self._overlay.remove(window)  # se cerró: se volverá a buscar
                    self._overlay_at = 0.0
                    continue
                boxes.append((-int(origin.x), -int(origin.y), int(geometry.width), int(geometry.height)))
            return boxes

    def grab(self, window: WindowInfo) -> RGBImage | None:
        current = {w.id: w for w in self.list_windows()}.get(window.id)
        if current is None:
            return None
        boxes = self.overlay_boxes()
        shot = self._mss().grab(
            {"left": current.left, "top": current.top, "width": current.width, "height": current.height}
        )
        bgra = np.frombuffer(shot.bgra, dtype=np.uint8).reshape(shot.height, shot.width, 4)
        image: RGBImage = np.ascontiguousarray(bgra[:, :, 2::-1])
        blank(image, current.left, current.top, boxes)
        return image


def _process_name(pid: int) -> str:
    if pid <= 0:
        return ""
    try:
        return Path(f"/proc/{pid}/comm").read_text(encoding="utf-8").strip()
    except OSError:
        return ""
