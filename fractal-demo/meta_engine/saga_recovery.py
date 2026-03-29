import os
import sqlite3
from datetime import datetime, timedelta, timezone

import httpx

from .telemetry import TelemetryClient

TELEMETRY = TelemetryClient(component="meta_engine")


def _auth_headers() -> dict[str, str]:
    token = os.getenv("FRACTAL_TOKEN", "")
    return {"X-Fractal-Token": token} if token else {}


async def patch_ec_state(metadata_url: str, chunk_id: str, payload: dict) -> None:
    async with httpx.AsyncClient(timeout=3.0) as client:
        await client.patch(
            f"{metadata_url}/chunk/{chunk_id}/ec-state",
            headers=_auth_headers(),
            json=payload,
        )


async def run_recovery(db_path: str, metadata_url: str) -> None:
    conn = sqlite3.connect(db_path, check_same_thread=False)
    conn.row_factory = sqlite3.Row

    rows = conn.execute(
        """
        SELECT chunk_id, morph_state, morph_started_at, epoch
        FROM chunk_ec_state
        WHERE morph_state != 'STABLE'
        """
    ).fetchall()

    now = datetime.now(timezone.utc)

    for row in rows:
        if not row["morph_started_at"]:
            continue
        try:
            started_at = datetime.fromisoformat(str(row["morph_started_at"]).replace("Z", "+00:00"))
        except ValueError:
            continue

        if now - started_at < timedelta(minutes=2):
            continue

        chunk_id = row["chunk_id"]
        state = row["morph_state"]

        TELEMETRY.post("saga_recovery", chunk_id=chunk_id, stuck_state=state, action="detected")

        if state == "PREPARING":
            await patch_ec_state(metadata_url, chunk_id, {"morph_state": "STABLE"})
            TELEMETRY.post(
                "saga_recovery",
                chunk_id=chunk_id,
                stuck_state=state,
                action="reset_to_stable",
            )
            continue

        if state == "DISTRIBUTED":
            await patch_ec_state(metadata_url, chunk_id, {"morph_state": "STABLE"})
            TELEMETRY.post(
                "saga_recovery",
                chunk_id=chunk_id,
                stuck_state=state,
                action="reset_to_stable_retry",
            )
            continue

        if state == "CLEANUP":
            old_epoch = int(row["epoch"]) - 1
            old_rows = conn.execute(
                """
                SELECT shard_id, node_url
                FROM ec_shards
                WHERE chunk_id = ? AND epoch = ?
                """,
                (chunk_id, old_epoch),
            ).fetchall()

            async with httpx.AsyncClient(timeout=3.0) as client:
                for shard in old_rows:
                    try:
                        await client.delete(
                            f"{shard['node_url']}/shard/{shard['shard_id']}",
                            headers=_auth_headers(),
                        )
                    except Exception:
                        continue

            await patch_ec_state(metadata_url, chunk_id, {"morph_state": "STABLE"})
            TELEMETRY.post(
                "saga_recovery",
                chunk_id=chunk_id,
                stuck_state=state,
                action="cleanup_replayed",
            )

    conn.close()
