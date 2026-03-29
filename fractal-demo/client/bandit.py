import random
from collections import deque

from .telemetry import TelemetryClient

TELEMETRY = TelemetryClient(component="client")


class SlidingWindowBandit:
    WINDOW_SIZE = 20

    def __init__(self) -> None:
        self._windows: dict[str, deque[float]] = {}

    def seed_node(self, node_url: str) -> None:
        self._windows.setdefault(node_url, deque(maxlen=self.WINDOW_SIZE))

    def _stats(self, node_url: str) -> tuple[float, float]:
        window = self._windows.get(node_url, deque())
        rewards = list(window)
        alpha = 1.0 + sum(rewards)
        beta = 1.0 + sum(1.0 - r for r in rewards)
        return alpha, beta

    def rank_nodes(self, node_urls: list[str]) -> list[str]:
        for url in node_urls:
            self.seed_node(url)
        scores = {u: random.betavariate(*self._stats(u)) for u in node_urls}
        return sorted(node_urls, key=lambda u: scores[u], reverse=True)

    def observe(self, node_url: str, latency_ms: float, success: bool) -> None:
        self.seed_node(node_url)
        reward = 0.0 if not success else max(0.0, 1.0 - latency_ms / 500.0)
        w = self._windows[node_url]
        w.append(reward)
        alpha, beta = self._stats(node_url)
        TELEMETRY.post(
            "bandit_update",
            node_url=node_url,
            reward=round(reward, 4),
            alpha=round(alpha, 4),
            beta=round(beta, 4),
            window_size=len(w),
        )
