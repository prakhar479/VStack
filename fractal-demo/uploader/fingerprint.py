import base64
import hashlib
import io
import struct
from pathlib import Path

import acoustid
import ffmpeg
import imagehash
from PIL import Image


def compute_visual_phash(chunk_path: Path) -> int:
    try:
        frame_bytes, _ = (
            ffmpeg.input(str(chunk_path), ss=2)
            .output("pipe:", vframes=1, format="image2", vcodec="png")
            .run(capture_stdout=True, capture_stderr=True, quiet=True)
        )
        if not frame_bytes:
            raise ValueError("empty_frame")
        image = Image.open(io.BytesIO(frame_bytes))
        hash_obj = imagehash.phash(image)
        return int(str(hash_obj), 16)
    except Exception:
        # Some short CMAF segments can miss a decodable frame at the sampled timestamp.
        # Use a deterministic fallback so dedup remains stable and ingest does not fail.
        return int.from_bytes(hashlib.sha256(chunk_path.read_bytes()).digest()[:8], "big")


def compute_audio_fp(chunk_path: Path) -> bytes:
    try:
        _duration, fp_encoded = acoustid.fingerprint_file(str(chunk_path))
        if isinstance(fp_encoded, bytes):
            raw = fp_encoded
        else:
            # pyacoustid returns a base64-like payload with optional missing padding.
            raw = base64.b64decode(str(fp_encoded) + "===")
        return raw[:32].ljust(32, b"\x00")
    except Exception:
        # Some media segments are silent or have no decodable audio stream.
        # Fall back to a deterministic, fixed-size fingerprint to keep dedup logic stable.
        return hashlib.sha256(chunk_path.read_bytes()).digest()[:32]


def build_embedding(visual_phash_int: int, audio_fp_bytes: bytes) -> bytes:
    phash_bytes = struct.pack(">Q", visual_phash_int)
    return phash_bytes + audio_fp_bytes[:32].ljust(32, b"\x00")
