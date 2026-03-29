import hashlib
import os
import tempfile
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from metadata.main import app
from uploader.abr_encoder import SegmentInfo, TierOutput
from uploader.main import upload_video


def _set_env(db_path: str) -> None:
    os.environ["DB_PATH"] = db_path
    os.environ["FRACTAL_TOKEN"] = "test-token"


def _mk_segment(path: Path, size: int) -> None:
    path.write_bytes((b"abc123" * (size // 6 + 1))[:size])


@pytest.mark.phase1
def test_phase1_uploader_and_manifest(monkeypatch):
    with tempfile.TemporaryDirectory() as td:
        db_path = str(Path(td) / "fractal.db")
        _set_env(db_path)

        with TestClient(app) as client:
            for node in ["http://edge-a:8080", "http://edge-b:8080", "http://edge-c:8080"]:
                r = client.post(
                    "/nodes/register",
                    headers={"X-Fractal-Token": "test-token"},
                    json={"node_url": node},
                )
                assert r.status_code == 201

            work = Path(td) / "segments"
            work.mkdir(parents=True, exist_ok=True)

            fake_outputs: dict[str, TierOutput] = {}
            for tier in ["720p", "1080p", "4K"]:
                tier_dir = work / tier
                tier_dir.mkdir(parents=True, exist_ok=True)
                init = tier_dir / f"{tier}_init.mp4"
                _mk_segment(init, 128)
                seg0 = tier_dir / f"{tier}_0000.m4s"
                seg1 = tier_dir / f"{tier}_0001.m4s"
                seg2 = tier_dir / f"{tier}_0002.m4s"
                _mk_segment(seg0, 1024)
                _mk_segment(seg1, 1536)
                _mk_segment(seg2, 2048)
                fake_outputs[tier] = TierOutput(
                    init_path=init,
                    segments=[
                        SegmentInfo(path=seg0, seq_num=0, duration_ms=2400),
                        SegmentInfo(path=seg1, seq_num=1, duration_ms=4100),
                        SegmentInfo(path=seg2, seq_num=2, duration_ms=3600),
                    ],
                )

            monkeypatch.setattr("uploader.main.ABREncoder.encode", lambda *_: fake_outputs)
            monkeypatch.setattr("uploader.main.compute_visual_phash", lambda p: int(hashlib.sha256(p.read_bytes()).hexdigest()[:16], 16))
            monkeypatch.setattr("uploader.main.compute_audio_fp", lambda p: hashlib.sha256(p.read_bytes()).digest())

            class FakeResp:
                def __init__(self, code: int):
                    self.status_code = code

            monkeypatch.setattr("uploader.main._http_put_shard", lambda *args, **kwargs: FakeResp(201))

            def fake_get_json(url: str, timeout: float = 3.0):
                assert url.endswith("/nodes")
                rr = client.get("/nodes", headers={"X-Fractal-Token": "test-token"})
                assert rr.status_code == 200
                return rr.json()

            def fake_post_json(url: str, payload: dict, timeout: float = 3.0):
                path = "/" + "/".join(url.split("/")[3:])
                rr = client.post(path, headers={"X-Fractal-Token": "test-token"}, json=payload)
                assert rr.status_code < 400, rr.text
                if rr.content:
                    return rr.json()
                return {}

            monkeypatch.setattr("uploader.main._http_get_json", fake_get_json)
            monkeypatch.setattr("uploader.main._http_post_json", fake_post_json)

            upload_video("dummy.mp4", "vid-1", "http://metadata:8000")

            resp = client.get(
                "/manifest/vid-1",
                params={"quality": "1080p"},
                headers={"X-Fractal-Token": "test-token"},
            )
            assert resp.status_code == 200
            manifest = resp.json()
            assert manifest["init_segment"]["chunk_id"]
            assert len(manifest["chunks"]) == 3
            assert manifest["chunks"][0]["duration_ms"] in {2400, 4100, 3600}

            durations = [c["duration_ms"] for c in manifest["chunks"]]
            assert len(set(durations)) > 1

            # Re-upload should trigger dedup against existing chunks.
            upload_video("dummy.mp4", "vid-2", "http://metadata:8000")

            dedup_rows = client.get(
                "/manifest/vid-2",
                params={"quality": "1080p"},
                headers={"X-Fractal-Token": "test-token"},
            ).json()["chunks"]
            matched = [c for c in dedup_rows if c["semantic_ref_id"] is not None]
            assert len(matched) >= 2
