from .telemetry import TelemetryClient

TELEMETRY = TelemetryClient(component="client")


class TierSwitcher:
    ALPHA = 0.3
    THRESHOLDS = [(8.0, "4K"), (2.0, "1080p"), (0.0, "720p")]

    def __init__(self, initial_tier: str = "1080p") -> None:
        self.current_tier = initial_tier
        self.ewma_mbps = 5.0

    def update(self, raw_size_bytes: int, fetch_s: float, seq_num: int, client_id: str) -> str | None:
        if fetch_s <= 0:
            return None

        sample_mbps = (raw_size_bytes * 8) / (fetch_s * 1_000_000)
        self.ewma_mbps = self.ALPHA * sample_mbps + (1 - self.ALPHA) * self.ewma_mbps

        TELEMETRY.post(
            "throughput_sample",
            client_id=client_id,
            seq_num=seq_num,
            chunk_bytes=raw_size_bytes,
            fetch_s=round(fetch_s, 3),
            mbps=round(sample_mbps, 2),
            ewma_mbps=round(self.ewma_mbps, 2),
            current_tier=self.current_tier,
        )

        target = "720p"
        for threshold, tier in self.THRESHOLDS:
            if self.ewma_mbps >= threshold:
                target = tier
                break

        if target != self.current_tier:
            old_tier = self.current_tier
            self.current_tier = target
            TELEMETRY.post(
                "tier_switch",
                client_id=client_id,
                from_tier=old_tier,
                to_tier=target,
                ewma_mbps=round(self.ewma_mbps, 2),
                seq_num=seq_num,
            )
            return target

        return None
