import os
import sqlite3
import time

from fastapi import APIRouter, Depends, HTTPException, status

from ..db import db_lock, get_db
from ..models import (
    ChunkEcPatchRequest,
    ChunkEcPatchResponse,
    ShardRegisterRequest,
    ShardRegisterResponse,
)
from ..telemetry import TelemetryClient

router = APIRouter()
telemetry = TelemetryClient(component="metadata", dashboard_url=os.getenv("DASHBOARD_URL"))


def _is_locked_error(exc: sqlite3.OperationalError) -> bool:
    return "locked" in str(exc).lower()


@router.post("/shard/register", response_model=ShardRegisterResponse, status_code=status.HTTP_201_CREATED)
def register_shard(payload: ShardRegisterRequest, conn: sqlite3.Connection = Depends(get_db)) -> ShardRegisterResponse:
    delay = 0.05
    for attempt in range(5):
        with db_lock():
            try:
                conn.execute(
                    """
                    INSERT INTO ec_shards (shard_id, chunk_id, epoch, shard_index, node_url, shard_hash)
                    VALUES (?, ?, ?, ?, ?, ?)
                    """,
                    (
                        payload.shard_id,
                        payload.chunk_id,
                        payload.epoch,
                        payload.shard_index,
                        payload.node_url,
                        payload.shard_hash,
                    ),
                )
                conn.execute(
                    """
                    INSERT INTO edge_nodes (node_url, shard_count, last_seen)
                    VALUES (?, 0, CURRENT_TIMESTAMP)
                    ON CONFLICT(node_url) DO UPDATE SET last_seen = CURRENT_TIMESTAMP
                    """,
                    (payload.node_url,),
                )
                conn.execute(
                    "UPDATE edge_nodes SET shard_count = shard_count + 1 WHERE node_url = ?",
                    (payload.node_url,),
                )
                conn.commit()
                break
            except sqlite3.IntegrityError as exc:
                conn.rollback()
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail={"error": "shard_exists", "detail": str(exc)},
                ) from exc
            except sqlite3.OperationalError as exc:
                conn.rollback()
                if not _is_locked_error(exc):
                    raise
                if attempt == 4:
                    raise HTTPException(
                        status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                        detail={"error": "db_locked", "detail": str(exc)},
                    ) from exc

        time.sleep(delay)
        delay *= 2

    telemetry.post(
        "shard_registered",
        shard_id=payload.shard_id,
        chunk_id=payload.chunk_id,
        node_url=payload.node_url,
        shard_index=payload.shard_index,
    )
    return ShardRegisterResponse(shard_id=payload.shard_id)


@router.patch("/chunk/{chunk_id}/ec-state", response_model=ChunkEcPatchResponse)
def patch_chunk_ec_state(
    chunk_id: str,
    payload: ChunkEcPatchRequest,
    conn: sqlite3.Connection = Depends(get_db),
) -> ChunkEcPatchResponse:
    assignments = ["morph_state = ?"]
    values: list[object] = [payload.morph_state]

    if payload.format is not None:
        assignments.append("format = ?")
        values.append(payload.format)
    if payload.epoch is not None:
        assignments.append("epoch = ?")
        values.append(payload.epoch)
    if payload.dwell_until is not None:
        assignments.append("dwell_until = ?")
        values.append(payload.dwell_until)

    if payload.morph_state == "STABLE":
        assignments.append("morph_started_at = NULL")
    else:
        assignments.append("morph_started_at = CURRENT_TIMESTAMP")

    values.append(chunk_id)

    delay = 0.05
    for attempt in range(5):
        with db_lock():
            try:
                cursor = conn.execute(
                    f"UPDATE chunk_ec_state SET {', '.join(assignments)} WHERE chunk_id = ?",
                    tuple(values),
                )
                if cursor.rowcount == 0:
                    conn.rollback()
                    raise HTTPException(
                        status_code=status.HTTP_404_NOT_FOUND,
                        detail={"error": "chunk_not_found", "detail": f"Unknown chunk {chunk_id}"},
                    )
                conn.commit()
                break
            except sqlite3.OperationalError as exc:
                conn.rollback()
                if not _is_locked_error(exc):
                    raise
                if attempt == 4:
                    raise HTTPException(
                        status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                        detail={"error": "db_locked", "detail": str(exc)},
                    ) from exc

        time.sleep(delay)
        delay *= 2

    return ChunkEcPatchResponse(chunk_id=chunk_id, morph_state=payload.morph_state)
