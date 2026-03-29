import os
import sqlite3
import struct

from fastapi import APIRouter, Depends

from ..db import db_lock, get_db
from ..models import DedupCheckRequest, DedupCheckResponse
from ..telemetry import TelemetryClient

router = APIRouter()
telemetry = TelemetryClient(component="metadata", dashboard_url=os.getenv("DASHBOARD_URL"))


def _hamming_hex(a_hex: str, b_hex: str) -> int:
    return (int(a_hex, 16) ^ int(b_hex, 16)).bit_count()


def _hamming_bytes(a: bytes, b: bytes) -> int:
    if len(a) != len(b):
        return max(len(a), len(b)) * 8
    return sum((x ^ y).bit_count() for x, y in zip(a, b))


def _build_query_embedding(visual_phash_hex: str, audio_fp_hex: str) -> bytes:
    phash_int = int(visual_phash_hex, 16)
    audio_bytes = bytes.fromhex(audio_fp_hex)
    return struct.pack(">Q", phash_int) + audio_bytes[:32].ljust(32, b"\x00")


def _fetch_candidates(conn: sqlite3.Connection, embedding: bytes) -> list[sqlite3.Row]:
    """
    Prefer sqlite-vec ANN candidates. Fall back to scan if sqlite-vec query shape
    is unavailable at runtime.
    """
    try:
        return conn.execute(
            """
            SELECT m.chunk_id, cv.distance
            FROM chunk_vectors cv
            JOIN chunk_vector_map m ON m.vec_rowid = cv.rowid
            WHERE embedding MATCH ? AND k = 20
            ORDER BY distance ASC
            """,
            (embedding,),
        ).fetchall()
    except sqlite3.Error:
        return conn.execute(
            """
            SELECT chunk_id, 0.0 as distance
                        FROM fractal_chunks
                        WHERE is_init_segment = 0
                            AND visual_phash IS NOT NULL
                            AND audio_fp IS NOT NULL
                        LIMIT 500
            """
        ).fetchall()


@router.post("/dedup/check", response_model=DedupCheckResponse)
def check_dedup(payload: DedupCheckRequest, conn: sqlite3.Connection = Depends(get_db)) -> DedupCheckResponse:
    query_embedding = _build_query_embedding(payload.visual_phash, payload.audio_fp)
    query_audio = bytes.fromhex(payload.audio_fp)

    with db_lock():
        candidates = _fetch_candidates(conn, query_embedding)

        for cand in candidates:
            chunk = conn.execute(
                """
                SELECT chunk_id, audio_fp, visual_phash, quality_tier, seq_num
                FROM fractal_chunks
                WHERE chunk_id = ?
                  AND is_init_segment = 0
                  AND visual_phash IS NOT NULL
                  AND audio_fp IS NOT NULL
                """,
                (cand["chunk_id"],),
            ).fetchone()
            if chunk is None:
                continue

            # Safety constraints: tier and sequence must match exactly.
            if chunk["quality_tier"] != payload.quality_tier:
                continue
            if chunk["seq_num"] != payload.seq_num:
                continue

            vis_dist = _hamming_hex(payload.visual_phash, chunk["visual_phash"])
            if vis_dist >= 10:
                continue

            cand_audio = bytes.fromhex(chunk["audio_fp"])
            aud_dist = _hamming_bytes(query_audio, cand_audio)
            if aud_dist >= 40:
                continue

            telemetry.post(
                "dedup_match",
                uploaded_chunk_id=payload.uploaded_chunk_id or "",
                matched_chunk_id=chunk["chunk_id"],
                video_id=payload.video_id or "",
            )
            return DedupCheckResponse(duplicate=True, matched_chunk_id=chunk["chunk_id"])

    return DedupCheckResponse(duplicate=False, matched_chunk_id=None)
