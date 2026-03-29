import sqlite3
import time

from fastapi import APIRouter, Depends, HTTPException, Response, status

from ..db import db_lock, get_db
from ..models import NodeInfo, NodeRegisterRequest, NodesResponse

router = APIRouter()


@router.get("/nodes", response_model=NodesResponse)
def list_nodes(conn: sqlite3.Connection = Depends(get_db)) -> NodesResponse:
    with db_lock():
        rows = conn.execute(
            "SELECT node_url, shard_count FROM edge_nodes ORDER BY shard_count ASC, node_url ASC"
        ).fetchall()

    return NodesResponse(
        nodes=[NodeInfo(node_url=row["node_url"], shard_count=row["shard_count"]) for row in rows]
    )


@router.post("/nodes/register", status_code=status.HTTP_201_CREATED)
def register_node(payload: NodeRegisterRequest, conn: sqlite3.Connection = Depends(get_db)) -> Response:
    for attempt in range(8):
        try:
            with db_lock():
                conn.execute(
                    """
                    INSERT INTO edge_nodes (node_url, shard_count, last_seen)
                    VALUES (?, 0, CURRENT_TIMESTAMP)
                    ON CONFLICT(node_url) DO UPDATE SET last_seen = CURRENT_TIMESTAMP
                    """,
                    (payload.node_url,),
                )
                conn.commit()
            return Response(status_code=status.HTTP_201_CREATED)
        except sqlite3.OperationalError as exc:
            if "database is locked" not in str(exc).lower():
                raise
            with db_lock():
                conn.rollback()
            if attempt == 7:
                raise HTTPException(
                    status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                    detail={"error": "db_busy", "detail": "metadata_db_busy_retry"},
                ) from exc
            time.sleep(0.1 * (attempt + 1))

    raise HTTPException(
        status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
        detail={"error": "db_busy", "detail": "metadata_db_busy_retry"},
    )
