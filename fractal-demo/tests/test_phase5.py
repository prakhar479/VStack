import hashlib
import os
import tempfile
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from metadata.main import app


def _set_env(db_path: str) -> None:
    os.environ["DB_PATH"] = db_path
    os.environ["FRACTAL_TOKEN"] = "test-token"


def _register_chunk(client: TestClient, payload: dict) -> None:
    resp = client.post("/chunk/register", headers={"X-Fractal-Token": "test-token"}, json=payload)
    assert resp.status_code == 201, resp.text


def _register_shard(client: TestClient, payload: dict) -> None:
    resp = client.post("/shard/register", headers={"X-Fractal-Token": "test-token"}, json=payload)
    assert resp.status_code == 201, resp.text


@pytest.mark.phase5
def test_phase5_dedup_safety_constraints() -> None:
    with tempfile.TemporaryDirectory() as td:
        db_path = str(Path(td) / "phase5_dedup.db")
        _set_env(db_path)

        with TestClient(app) as client:
            base_chunk_id = "base-1080p-0000"
            visual = "0123456789abcdef"
            audio = "ab" * 32

            _register_chunk(
                client,
                {
                    "chunk_id": base_chunk_id,
                    "video_id": "video-a",
                    "seq_num": 0,
                    "quality_tier": "1080p",
                    "is_init_segment": False,
                    "duration_ms": 3000,
                    "semantic_ref_id": None,
                    "visual_phash": visual,
                    "audio_fp": audio,
                    "merkle_root": hashlib.sha256(b"root").hexdigest(),
                    "raw_size": 1234,
                },
            )

            same_req = {
                "visual_phash": visual,
                "audio_fp": audio,
                "quality_tier": "1080p",
                "seq_num": 0,
                "uploaded_chunk_id": "upload-1",
                "video_id": "video-b",
            }
            same_resp = client.post("/dedup/check", headers={"X-Fractal-Token": "test-token"}, json=same_req)
            assert same_resp.status_code == 200
            assert same_resp.json()["duplicate"] is True
            assert same_resp.json()["matched_chunk_id"] == base_chunk_id

            cross_tier_resp = client.post(
                "/dedup/check",
                headers={"X-Fractal-Token": "test-token"},
                json={**same_req, "quality_tier": "720p"},
            )
            assert cross_tier_resp.status_code == 200
            assert cross_tier_resp.json()["duplicate"] is False

            shifted_seq_resp = client.post(
                "/dedup/check",
                headers={"X-Fractal-Token": "test-token"},
                json={**same_req, "seq_num": 1},
            )
            assert shifted_seq_resp.status_code == 200
            assert shifted_seq_resp.json()["duplicate"] is False


@pytest.mark.phase5
def test_phase5_manifest_resolves_semantic_reference_chunk() -> None:
    with tempfile.TemporaryDirectory() as td:
        db_path = str(Path(td) / "phase5_manifest.db")
        _set_env(db_path)

        with TestClient(app) as client:
            source_chunk_id = "source-1080p-0000"
            source_hash = hashlib.sha256(b"source-shard").hexdigest()
            source_merkle = hashlib.sha256((source_hash * 3).encode()).hexdigest()

            _register_chunk(
                client,
                {
                    "chunk_id": source_chunk_id,
                    "video_id": "video-source",
                    "seq_num": 0,
                    "quality_tier": "1080p",
                    "is_init_segment": False,
                    "duration_ms": 3100,
                    "semantic_ref_id": None,
                    "visual_phash": "1111111111111111",
                    "audio_fp": "22" * 32,
                    "merkle_root": source_merkle,
                    "raw_size": 777,
                },
            )
            _register_shard(
                client,
                {
                    "shard_id": "source-s0",
                    "chunk_id": source_chunk_id,
                    "epoch": 1,
                    "shard_index": 0,
                    "node_url": "http://edge-a:8080",
                    "shard_hash": source_hash,
                },
            )

            init_hash = hashlib.sha256(b"init-shard").hexdigest()
            init_merkle = hashlib.sha256((init_hash * 3).encode()).hexdigest()
            _register_chunk(
                client,
                {
                    "chunk_id": "video-b-init",
                    "video_id": "video-b",
                    "seq_num": -1,
                    "quality_tier": "1080p",
                    "is_init_segment": True,
                    "duration_ms": None,
                    "semantic_ref_id": None,
                    "visual_phash": None,
                    "audio_fp": None,
                    "merkle_root": init_merkle,
                    "raw_size": 64,
                },
            )
            _register_shard(
                client,
                {
                    "shard_id": "video-b-init-s0",
                    "chunk_id": "video-b-init",
                    "epoch": 1,
                    "shard_index": 0,
                    "node_url": "http://edge-a:8080",
                    "shard_hash": init_hash,
                },
            )

            _register_chunk(
                client,
                {
                    "chunk_id": "video-b-dup-0000",
                    "video_id": "video-b",
                    "seq_num": 0,
                    "quality_tier": "1080p",
                    "is_init_segment": False,
                    "duration_ms": 3100,
                    "semantic_ref_id": source_chunk_id,
                    "visual_phash": "3333333333333333",
                    "audio_fp": "44" * 32,
                    "merkle_root": "0" * 64,
                    "raw_size": 1,
                },
            )

            manifest_resp = client.get(
                "/manifest/video-b",
                params={"quality": "1080p"},
                headers={"X-Fractal-Token": "test-token"},
            )
            assert manifest_resp.status_code == 200, manifest_resp.text
            manifest = manifest_resp.json()

            assert manifest["init_segment"]["chunk_id"] == "video-b-init"
            assert len(manifest["chunks"]) == 1

            resolved_chunk = manifest["chunks"][0]
            assert resolved_chunk["chunk_id"] == "video-b-dup-0000"
            assert resolved_chunk["semantic_ref_id"] == source_chunk_id
            assert resolved_chunk["merkle_root"] == source_merkle
            assert resolved_chunk["raw_size"] == 777
            assert resolved_chunk["shards"][0]["shard_id"] == "source-s0"
