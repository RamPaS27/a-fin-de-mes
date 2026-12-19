"""Ejecución de servicios fuera del hilo de la interfaz (QThreadPool).

Los archivos de más de `LARGE_ROWS` filas se procesan en segundo plano; los pequeños, en línea
(el resultado llega igualmente por los mismos callbacks, ya dentro de `run`). La primera lectura
de un archivo (o de una hoja) siempre va en segundo plano: hasta leerlo no se sabe cuántas filas
tiene, y el tamaño en bytes no sirve de pista (un xlsx de 5000 filas pesa menos de 100 KB).
"""
from __future__ import annotations

import itertools
from collections.abc import Callable
from typing import Any

from PySide6.QtCore import QObject, QRunnable, QThreadPool, Signal, Slot

LARGE_ROWS = 2000


def is_large(rows: int) -> bool:
    return rows > LARGE_ROWS


class _Signals(QObject):
    finished = Signal(int, object)
    failed = Signal(int, object)


class _Task(QRunnable):
    def __init__(self, job_id: int, fn: Callable[[], Any], signals: _Signals) -> None:
        super().__init__()
        self.setAutoDelete(True)
        self._id, self._fn, self._signals = job_id, fn, signals

    def run(self) -> None:
        try:
            result = self._fn()
        except Exception as exc:  # noqa: BLE001  (se devuelve al hilo de la interfaz)
            self._signals.failed.emit(self._id, exc)
        else:
            self._signals.finished.emit(self._id, result)


class TaskRunner(QObject):
    """Lanza funciones y entrega el resultado en el hilo de la interfaz."""

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._ids = itertools.count(1)
        self._jobs: dict[int, tuple[_Signals, Callable[[Any], None], Callable[[Exception], None]]] = {}

    @property
    def busy(self) -> bool:
        return bool(self._jobs)

    def run(self, fn: Callable[[], Any], on_done: Callable[[Any], None],
            on_error: Callable[[Exception], None], *, background: bool) -> None:
        if not background:
            try:
                result = fn()
            except Exception as exc:  # noqa: BLE001
                on_error(exc)
            else:
                on_done(result)
            return
        job_id = next(self._ids)
        signals = _Signals()
        signals.finished.connect(self._on_finished)
        signals.failed.connect(self._on_failed)
        self._jobs[job_id] = (signals, on_done, on_error)
        QThreadPool.globalInstance().start(_Task(job_id, fn, signals))

    @Slot(int, object)
    def _on_finished(self, job_id: int, result: object) -> None:
        job = self._jobs.pop(job_id, None)
        if job:
            job[1](result)

    @Slot(int, object)
    def _on_failed(self, job_id: int, exc: object) -> None:
        job = self._jobs.pop(job_id, None)
        if job:
            job[2](exc)  # type: ignore[arg-type]
