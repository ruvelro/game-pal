"""Apertura de las bases de datos SQLite de game-pal.

Un fichero dañado (un apagón a media escritura, un disco lleno) no debe impedir arrancar: se aparta con otro
nombre, por si el jugador quiere recuperarlo, y se empieza con una base nueva.
"""

from __future__ import annotations

import logging
import sqlite3
import time
from collections.abc import Callable
from pathlib import Path

log = logging.getLogger(__name__)


def _connect(path: Path, setup: Callable[[sqlite3.Connection], None], check: bool) -> sqlite3.Connection:
    db = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
    try:
        db.row_factory = sqlite3.Row
        if check:
            row = db.execute("PRAGMA quick_check(1)").fetchone()
            if row is None or row[0] != "ok":
                raise sqlite3.DatabaseError(f"quick_check: {row[0] if row else 'sin respuesta'}")
        setup(db)
    except BaseException:
        db.close()
        raise
    return db


def set_aside(path: Path) -> Path | None:
    """Aparta una base dañada y sus ficheros auxiliares. Devuelve el nombre nuevo, o None si no se pudo."""
    target = path.with_name(f"{path.name}.corrupt-{time.strftime('%Y%m%d-%H%M%S')}")
    try:
        path.replace(target)
    except OSError:
        return None
    for suffix in ("-wal", "-shm", "-journal"):
        path.with_name(path.name + suffix).unlink(missing_ok=True)
    return target


def open_database(path: Path, setup: Callable[[sqlite3.Connection], None], *, check: bool = True) -> sqlite3.Connection:
    """Abre la base y prepara su esquema con `setup`. Si está dañada, la aparta y crea una nueva.

    `check` repasa el fichero al abrir (rápido en bases pequeñas); sin él solo se detecta lo que impide abrirla.
    Un fichero bloqueado o sin permisos no es una base dañada: ese error se deja pasar.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        return _connect(path, setup, check)
    except sqlite3.DatabaseError as exc:
        if isinstance(exc, sqlite3.OperationalError) and "malformed" not in str(exc):
            raise
        aside = set_aside(path)
        if aside is None:
            raise
        log.error(
            "La base de datos %s está dañada (%s): se guarda como %s y se crea una nueva", path.name, exc, aside.name
        )
        return _connect(path, setup, False)
