"""Coupe-circuit anti-siphon (docs/specs/02).

Score sur une fenêtre glissante (défaut 15 min) = somme, sur les notes DISTINCTES, du poids
maximal observé : lecture (``read_note``) = 1, apparition dans un snippet de recherche = 0,2.
Si le score projeté dépasse le seuil (défaut 150), l'appel est refusé et le jeton suspendu.
"""

from __future__ import annotations

import threading
import time
from collections import deque
from collections.abc import Callable, Iterable

READ_WEIGHT = 1.0


class CircuitBreaker:
    def __init__(self, clock: Callable[[], float] = time.time, snippet_weight: float = 0.2) -> None:
        self.clock = clock
        self.snippet_weight = snippet_weight
        self._lock = threading.Lock()
        self._events: dict[str, deque[tuple[float, str, float]]] = {}

    def _score(self, events: Iterable[tuple[float, str, float]], extra: dict[str, float]) -> float:
        best: dict[str, float] = {}
        for _, path, w in events:
            if w > best.get(path, 0.0):
                best[path] = w
        for path, w in extra.items():
            if w > best.get(path, 0.0):
                best[path] = w
        return sum(best.values())

    def account(
        self,
        key: str,
        reads: Iterable[str],
        snippets: Iterable[str],
        threshold: int,
        window_min: int,
    ) -> tuple[bool, float]:
        """Enregistre les notes touchées. Renvoie (déclenché, score). Si déclenché, rien n'est
        enregistré : l'appelant refuse la réponse et suspend le jeton."""
        now = self.clock()
        new: dict[str, float] = {}
        for p in snippets:
            new[p] = max(new.get(p, 0.0), self.snippet_weight)
        for p in reads:
            new[p] = READ_WEIGHT
        with self._lock:
            dq = self._events.setdefault(key, deque())
            horizon = now - window_min * 60
            while dq and dq[0][0] <= horizon:
                dq.popleft()
            score = self._score(dq, new)
            if score > threshold + 1e-9:
                return True, score
            for p, w in new.items():
                dq.append((now, p, w))
            return False, score

    def score(self, key: str, window_min: int) -> float:
        now = self.clock()
        with self._lock:
            dq = self._events.get(key, deque())
            return self._score([e for e in dq if e[0] > now - window_min * 60], {})

    def warm(self, key: str, events: Iterable[tuple[float, str, float]]) -> None:
        with self._lock:
            self._events[key] = deque(sorted(events))

    def reset(self, key: str) -> None:
        with self._lock:
            self._events.pop(key, None)
