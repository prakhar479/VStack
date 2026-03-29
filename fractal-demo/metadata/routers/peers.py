import sqlite3

from fastapi import APIRouter, Depends

from ..db import db_lock, get_db
from ..models import PeerInfo, PeerRegisterRequest, PeersResponse

router = APIRouter()


@router.post("/peers/register")
def register_peer(payload: PeerRegisterRequest, conn: sqlite3.Connection = Depends(get_db)) -> dict[str, int | str]:
    with db_lock():
        conn.execute(
            """
            INSERT INTO active_peers (peer_id, listen_addr, last_heartbeat)
            VALUES (?, ?, CURRENT_TIMESTAMP)
            ON CONFLICT(peer_id) DO UPDATE SET
                listen_addr = excluded.listen_addr,
                last_heartbeat = CURRENT_TIMESTAMP
            """,
            (payload.peer_id, payload.listen_addr),
        )

        conn.execute("DELETE FROM peer_videos WHERE peer_id = ?", (payload.peer_id,))
        for video_id in payload.video_ids:
            conn.execute(
                "INSERT OR IGNORE INTO peer_videos (peer_id, video_id) VALUES (?, ?)",
                (payload.peer_id, video_id),
            )

        conn.commit()

    return {"peer_id": payload.peer_id, "video_count": len(payload.video_ids)}


@router.get("/peers/{video_id}", response_model=PeersResponse)
def list_peers(video_id: str, conn: sqlite3.Connection = Depends(get_db)) -> PeersResponse:
    with db_lock():
        rows = conn.execute(
            """
            SELECT ap.peer_id, ap.listen_addr
            FROM active_peers ap
            JOIN peer_videos pv ON pv.peer_id = ap.peer_id
            WHERE pv.video_id = ?
              AND ap.last_heartbeat >= datetime('now', '-30 seconds')
            ORDER BY ap.peer_id ASC
            """,
            (video_id,),
        ).fetchall()

    peers = [PeerInfo(peer_id=row["peer_id"], listen_addr=row["listen_addr"]) for row in rows]
    return PeersResponse(peers=peers)
