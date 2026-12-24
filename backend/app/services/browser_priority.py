"""Сигнал из асинхронной очереди задач в поток браузерного прогрева.

Браузер в воркере один. Долгий TikTok-прогрев периодически проверяет этот
сигнал и освобождает браузер, когда начинается публикация.
"""

from threading import Event, Lock

_lock = Lock()
_posting = Event()
_active_postings = 0


def posting_started() -> None:
    global _active_postings
    with _lock:
        _active_postings += 1
        _posting.set()


def posting_finished() -> None:
    global _active_postings
    with _lock:
        _active_postings = max(0, _active_postings - 1)
        if _active_postings == 0:
            _posting.clear()


def posting_requested() -> bool:
    return _posting.is_set()
