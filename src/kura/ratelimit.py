"""Débit et quota de volume par jeton (fenêtres glissantes exactes, en mémoire).

- requêtes : ``rate_per_min`` sur 60 s et ``rate_per_day`` sur 24 h ;
- octets renvoyés : ``bytes_per_hour`` sur 3 600 s.
L'état est reconstruit depuis le journal d'audit au démarrage (:meth:`warm`), pour qu'un
redémarrage ne remette pas les compteurs à zéro.
"""

from __future__ import annotations

import math
import threading
import time
from collections import deque
from collections.abc import Callable, Iterable

MINUTE = 60.0
DAY = 86_400.0
HOUR = 3_600.0


class RateLimiter:
    def __init__(self, clock: Callable[[], float] = time.time) -> None:
        self.clock = clock
        self._lock = threading.Lock()
        self._req: dict[str, deque[float]] = {}
        self._bytes: dict[str, deque[tuple[float, int]]] = {}

    @staticmethod
    def _prune(dq: deque[float], horizon: float) -> None:
        while dq and dq[0] <= horizon:
            dq.popleft()

    def check_request(self, key: str, per_min: int, per_day: int) -> float | None:
        """Consomme une requête. Renvoie ``retry_after`` (s) si la limite est atteinte, sinon None."""
        now = self.clock()
        with self._lock:
            dq = self._req.setdefault(key, deque())
            self._prune(dq, now - DAY)
            recent = [t for t in dq if t > now - MINUTE]
            if len(recent) >= per_min:
                return max(1.0, math.ceil(recent[-per_min] + MINUTE - now))
            if len(dq) >= per_day:
                return max(1.0, math.ceil(dq[-per_day] + DAY - now))
            dq.append(now)
            return None

    def _bytes_used(self, key: str, now: float) -> tuple[deque[tuple[float, int]], int]:
        dq = self._bytes.setdefault(key, deque())
        while dq and dq[0][0] <= now - HOUR:
            dq.popleft()
        return dq, sum(n for _, n in dq)

    def bytes_retry_after(self, key: str, quota: int) -> float | None:
        """Avant l'appel : quota déjà épuisé ?"""
        now = self.clock()
        with self._lock:
            dq, used = self._bytes_used(key, now)
            if used < quota:
                return None
            return max(1.0, math.ceil(dq[0][0] + HOUR - now)) if dq else 1.0

    def consume_bytes(self, key: str, n: int, quota: int) -> float | None:
        """Après calcul de la réponse : l'enregistre si elle tient dans le quota, sinon refuse
        (la réponse n'est alors PAS envoyée) et renvoie ``retry_after``."""
        now = self.clock()
        with self._lock:
            dq, used = self._bytes_used(key, now)
            if used + n > quota:
                if not dq:
                    return HOUR
                # Délai jusqu'à ce que suffisamment d'octets sortent de la fenêtre.
                need = used + n - quota
                freed = 0
                for ts, b in dq:
                    freed += b
                    if freed >= need:
                        return max(1.0, math.ceil(ts + HOUR - now))
                return HOUR
            dq.append((now, n))
            return None

    def record_bytes(self, key: str, n: int) -> None:
        with self._lock:
            self._bytes.setdefault(key, deque()).append((self.clock(), n))

    def remaining(self, key: str, per_min: int, per_day: int, bytes_quota: int) -> dict[str, int]:
        now = self.clock()
        with self._lock:
            dq = self._req.get(key, deque())
            in_min = sum(1 for t in dq if t > now - MINUTE)
            in_day = sum(1 for t in dq if t > now - DAY)
            _, used = self._bytes_used(key, now)
        return {
            "requests_this_minute": max(0, per_min - in_min),
            "requests_today": max(0, per_day - in_day),
            "bytes_this_hour": max(0, bytes_quota - used),
        }

    def warm(self, key: str, request_times: Iterable[float], byte_events: Iterable[tuple[float, int]]) -> None:
        with self._lock:
            self._req[key] = deque(sorted(request_times))
            self._bytes[key] = deque(sorted(byte_events))

    def reset(self, key: str) -> None:
        with self._lock:
            self._req.pop(key, None)
            self._bytes.pop(key, None)
