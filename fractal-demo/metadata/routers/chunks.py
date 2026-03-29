import os
import sqlite3
import struct
import time

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status

from ..db import db_lock, get_db
from ..models import (
    ChunkRegisterRequest,
    ChunkRegisterResponse,
    ManifestChunk,
    ManifestInitSegment,
    ManifestResponse,
    ManifestShard,
    Tier,
)
from ..telemetry import TelemetryClient

router = APIRouter()
telemetry = TelemetryClient(component="metadata", dashboard_url=os.getenv("DASHBOARD_URL"))


def _is_locked_error(exc: sqlite3.OperationalError) -> bool:
    return "locked" in str(exc).lower()


def _build_embedding_bytes(visual_phash_hex: str, audio_fp_hex: str) -> bytes:
    visual_int = int(visual_phash_hex, 16)
    phash_bytes = struct.pack(">Q", visual_int)
    audio_bytes = bytes.fromhex(audio_fp_hex)
    return phash_bytes + audio_bytes[:32].ljust(32, b"\x00")


def _upsert_chunk_vector(conn: sqlite3.Connection, chunk_id: str, embedding: bytes) -> None:
    existing = conn.execute(
        "SELECT vec_rowid FROM chunk_vector_map WHERE chunk_id = ?",
        (chunk_id,),
    ).fetchone()
    if existing is not None:
        conn.execute("DELETE FROM chunk_vectors WHERE rowid = ?", (existing["vec_rowid"],))

    cursor = conn.execute(
        "INSERT INTO chunk_vectors (embedding) VALUES (?)",
        (embedding,),
    )
    vec_rowid = cursor.lastrowid
    conn.execute(
        """
        INSERT INTO chunk_vector_map (vec_rowid, chunk_id)
        VALUES (?, ?)
        ON CONFLICT(chunk_id) DO UPDATE SET vec_rowid = excluded.vec_rowid
        """,
        (vec_rowid, chunk_id),
    )


@router.post("/chunk/register", response_model=ChunkRegisterResponse, status_code=status.HTTP_201_CREATED)
def register_chunk(payload: ChunkRegisterRequest, conn: sqlite3.Connection = Depends(get_db)) -> ChunkRegisterResponse:
    delay = 0.05
    for attempt in range(5):
        with db_lock():
            try:
                conn.execute(
                    """
                    INSERT INTO fractal_chunks (
                        chunk_id, video_id, seq_num, quality_tier, is_init_segment,
                        duration_ms, semantic_ref_id, visual_phash, audio_fp,
                        merkle_root, raw_size
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        payload.chunk_id,
                        payload.video_id,
                        payload.seq_num,
                        payload.quality_tier,
                        1 if payload.is_init_segment else 0,
                        payload.duration_ms,
                        payload.semantic_ref_id,
                        payload.visual_phash,
                        payload.audio_fp,
                        payload.merkle_root,
                        payload.raw_size,
                    ),
                )
                conn.execute(
                    """
                    INSERT INTO chunk_ec_state (chunk_id, epoch, format, heat_score, morph_state)
                    VALUES (?, 1, 'REP_3', 100.0, 'STABLE')
                    """,
                    (payload.chunk_id,),
                )

                if (not payload.is_init_segment) and payload.visual_phash and payload.audio_fp:
                    embedding = _build_embedding_bytes(payload.visual_phash, payload.audio_fp)
                    try:
                        _upsert_chunk_vector(conn, payload.chunk_id, embedding)
                    except sqlite3.Error:
                        # Keep ingest path available even if sqlite-vec embedding format differs.
                        pass

                conn.commit()
                break
            except ValueError as exc:
                conn.rollback()
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail={"error": "invalid_fingerprint", "detail": str(exc)},
                ) from exc
            except sqlite3.IntegrityError as exc:
                conn.rollback()
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail={"error": "chunk_exists", "detail": str(exc)},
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
        "chunk_registered",
        chunk_id=payload.chunk_id,
        video_id=payload.video_id,
        seq_num=payload.seq_num,
        quality_tier=payload.quality_tier,
        duration_ms=payload.duration_ms,
    )
    return ChunkRegisterResponse(chunk_id=payload.chunk_id)


@router.get("/manifest/{video_id}", response_model=ManifestResponse)
def get_manifest(
    video_id: str,
    request: Request,
    quality: Tier = Query(..., alias="quality"),
    conn: sqlite3.Connection = Depends(get_db),
) -> ManifestResponse:
    with db_lock():
        chunk_rows = conn.execute(
            """
            SELECT chunk_id, seq_num, duration_ms, semantic_ref_id, merkle_root, raw_size
            FROM fractal_chunks
            WHERE video_id = ? AND quality_tier = ?
            ORDER BY seq_num ASC
            """,
            (video_id, quality),
        ).fetchall()

        if not chunk_rows:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail={"error": "video_not_found", "detail": "No chunks found for requested tier"},
            )

        manifest_chunks: list[ManifestChunk] = []
        init_segment: ManifestInitSegment | None = None
        client_ip = request.client.host if request.client else None

        for chunk in chunk_rows:
            chunk_id = chunk["chunk_id"]
            effective_chunk_id = chunk["semantic_ref_id"] or chunk_id

            effective_merkle_root = chunk["merkle_root"]
            effective_raw_size = chunk["raw_size"]
            if chunk["semantic_ref_id"]:
                ref_row = conn.execute(
                    "SELECT merkle_root, raw_size FROM fractal_chunks WHERE chunk_id = ?",
                    (effective_chunk_id,),
                ).fetchone()
                if ref_row is None:
                    raise HTTPException(
                        status_code=status.HTTP_409_CONFLICT,
                        detail={
                            "error": "semantic_ref_missing",
                            "detail": f"Missing semantic_ref chunk {effective_chunk_id}",
                        },
                    )
                effective_merkle_root = ref_row["merkle_root"]
                effective_raw_size = ref_row["raw_size"]

            state_row = conn.execute(
                "SELECT format, epoch FROM chunk_ec_state WHERE chunk_id = ?",
                (effective_chunk_id,),
            ).fetchone()
            if state_row is None:
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail={"error": "state_missing", "detail": f"Missing ec state for chunk {effective_chunk_id}"},
                )

            shard_rows = conn.execute(
                """
                SELECT shard_id, shard_index, node_url, shard_hash
                FROM ec_shards
                WHERE chunk_id = ? AND epoch = ?
                ORDER BY shard_index ASC
                """,
                (effective_chunk_id, state_row["epoch"]),
            ).fetchall()
            shard_items = [
                ManifestShard(
                    shard_id=s["shard_id"],
                    shard_index=s["shard_index"],
                    node_url=s["node_url"],
                    shard_hash=s["shard_hash"],
                )
                for s in shard_rows
            ]

            conn.execute(
                "INSERT INTO chunk_access_log (chunk_id, client_ip) VALUES (?, ?)",
                (effective_chunk_id, client_ip),
            )

            if chunk["seq_num"] == -1:
                init_segment = ManifestInitSegment(
                    chunk_id=chunk_id,
                    merkle_root=effective_merkle_root,
                    raw_size=effective_raw_size,
                    shards=shard_items,
                    format=state_row["format"],
                    epoch=state_row["epoch"],
                )
            else:
                manifest_chunks.append(
                    ManifestChunk(
                        chunk_id=chunk_id,
                        seq_num=chunk["seq_num"],
                        duration_ms=chunk["duration_ms"],
                        format=state_row["format"],
                        epoch=state_row["epoch"],
                        merkle_root=effective_merkle_root,
                        raw_size=effective_raw_size,
                        semantic_ref_id=chunk["semantic_ref_id"],
                        shards=shard_items,
                    )
                )

        conn.commit()

    if init_segment is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={"error": "init_missing", "detail": "Init segment not found for requested tier"},
        )

    return ManifestResponse(
        video_id=video_id,
        quality_tier=quality,
        init_segment=init_segment,
        chunks=manifest_chunks,
    )
