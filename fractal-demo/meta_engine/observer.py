import asyncio
import os
import sqlite3
from datetime import datetime, timezone

import httpx

from .telemetry import TelemetryClient

ALPHA = 0.3
TELEMETRY = TelemetryClient(component="meta_engine")


def _auth_headers() -> dict[str, str]:
    token = os.getenv("FRACTAL_TOKEN", "")
    return {"X-Fractal-Token": token} if token else {}


def determine_target(fmt: str, heat: float) -> str | None:
    if fmt == "REP_3" and heat < 40:
        return "RS_4_2"
    if fmt == "RS_4_2" and heat < 15:
        return "RS_10_4"
    if fmt in ("RS_4_2", "RS_10_4") and heat > 70:
        return "REP_3"
    return None


async def trigger_morph(
    chunk_id: str,
    from_fmt: str,
    to_fmt: str,
    metadata_url: str,
    conn: sqlite3.Connection,
) -> None:
    async with httpx.AsyncClient(timeout=5.0) as client:
        nodes_resp = await client.get(f"{metadata_url}/nodes", headers=_auth_headers())
        nodes_resp.raise_for_status()
        nodes = nodes_resp.json().get("nodes", [])

        if not nodes:
            return

        orchestrator_url = nodes[0]["node_url"]
        peer_nodes = [n["node_url"] for n in nodes if n["node_url"] != orchestrator_url]

        row = conn.execute(
            "SELECT epoch FROM chunk_ec_state WHERE chunk_id = ?",
            (chunk_id,),
        ).fetchone()
        if row is None:
            return
        current_epoch = int(row["epoch"])
        new_epoch = current_epoch + 1

        shard_rows = conn.execute(
            """
            SELECT shard_id, shard_index, node_url
            FROM ec_shards
            WHERE chunk_id = ? AND epoch = ?
            ORDER BY shard_index ASC
            """,
            (chunk_id, current_epoch),
        ).fetchall()
        current_shards = [dict(r) for r in shard_rows]

        TELEMETRY.post(
            "morph_triggered",
            chunk_id=chunk_id,
            from_format=from_fmt,
            to_format=to_fmt,
            orchestrator_url=orchestrator_url,
        )

        resp = await client.post(
            f"{orchestrator_url}/cmd/morph",
            headers=_auth_headers(),
            json={
                "chunk_id": chunk_id,
                "current_format": from_fmt,
                "target_format": to_fmt,
                "current_epoch": current_epoch,
                "new_epoch": new_epoch,
                "current_shard_locations": current_shards,
                "peer_nodes": peer_nodes,
                "metadata_url": metadata_url,
                "dashboard_url": os.getenv("DASHBOARD_URL", ""),
            },
        )
        resp.raise_for_status()


async def run_observer(db_path: str, metadata_url: str, interval_s: int = 60) -> None:
    while True:
        await asyncio.sleep(interval_s)

        conn = sqlite3.connect(db_path, check_same_thread=False, timeout=10.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA busy_timeout=10000;")

        now = datetime.now(timezone.utc)
        rows = conn.execute(
            """
            SELECT chunk_id, heat_score, format, dwell_until
            FROM chunk_ec_state
            WHERE morph_state = 'STABLE'
            """
        ).fetchall()

        pending_morphs: list[tuple[str, str, str]] = []

        for row in rows:
            dwell_until = row["dwell_until"]
            if dwell_until:
                try:
                    dwell_dt = datetime.fromisoformat(str(dwell_until).replace("Z", "+00:00"))
                except ValueError:
                    dwell_dt = None
                if dwell_dt and dwell_dt > now:
                    continue

            access_count = conn.execute(
                """
                SELECT COUNT(*)
                FROM chunk_access_log
                WHERE chunk_id = ?
                  AND accessed_at > datetime('now', '-60 seconds')
                """,
                (row["chunk_id"],),
            ).fetchone()[0]

            new_heat = ALPHA * float(access_count) + (1 - ALPHA) * float(row["heat_score"])
            conn.execute(
                "UPDATE chunk_ec_state SET heat_score = ? WHERE chunk_id = ?",
                (new_heat, row["chunk_id"]),
            )

            TELEMETRY.post(
                "heat_update",
                chunk_id=row["chunk_id"],
                old_heat=float(row["heat_score"]),
                new_heat=new_heat,
                format=row["format"],
                access_count=int(access_count),
            )

            target = determine_target(str(row["format"]), new_heat)
            if target is not None:
                pending_morphs.append((row["chunk_id"], str(row["format"]), target))

        conn.commit()

        for chunk_id, from_fmt, to_fmt in pending_morphs:
            try:
                await trigger_morph(
                    chunk_id,
                    from_fmt,
                    to_fmt,
                    metadata_url,
                    conn,
                )
            except Exception as exc:
                TELEMETRY.post(
                    "observer_error",
                    level="ERROR",
                    chunk_id=chunk_id,
                    detail=str(exc),
                )

        conn.close()
