import json
import subprocess
from dataclasses import dataclass
from pathlib import Path

from .scene_detector import compute_segment_boundaries, detect_scene_cuts, get_video_duration


TIERS = {
    "720p": {"width": 1280, "height": 720, "vbitrate": "2500k", "abitrate": "128k"},
    "1080p": {"width": 1920, "height": 1080, "vbitrate": "5000k", "abitrate": "128k"},
    "4K": {"width": 3840, "height": 2160, "vbitrate": "15000k", "abitrate": "192k"},
}


@dataclass(slots=True)
class SegmentInfo:
    path: Path
    seq_num: int
    duration_ms: int


@dataclass(slots=True)
class TierOutput:
    init_path: Path
    segments: list[SegmentInfo]


def _run(cmd: list[str]) -> None:
    result = subprocess.run(cmd, capture_output=True, text=True, check=False)
    if result.returncode != 0:
        raise RuntimeError(f"Command failed: {' '.join(cmd)}\n{result.stderr}")


def ffprobe_duration(path: Path) -> float:
    cmd = [
        "ffprobe",
        "-v",
        "quiet",
        "-print_format",
        "json",
        "-show_streams",
        str(path),
    ]
    result = subprocess.run(cmd, capture_output=True, text=True, check=True)
    payload = json.loads(result.stdout)
    streams = payload.get("streams", [])
    if not streams:
        return 0.0
    duration = streams[0].get("duration")
    return float(duration) if duration is not None else 0.0


class ABREncoder:
    @staticmethod
    def encode(source_path: str, output_dir: Path, video_id: str) -> dict[str, TierOutput]:
        del video_id  # reserved for traceability naming if needed
        output_dir.mkdir(parents=True, exist_ok=True)

        cut_timestamps = detect_scene_cuts(source_path)
        total_duration = get_video_duration(source_path)
        boundaries = compute_segment_boundaries(cut_timestamps, total_duration)

        segment_times = ",".join(str(t) for t in boundaries[:-1])
        keyframe_expr = ",".join(str(round(t, 3)) for t in boundaries[:-1])

        outputs: dict[str, TierOutput] = {}

        for tier_name, params in TIERS.items():
            tier_dir = output_dir / tier_name
            tier_dir.mkdir(parents=True, exist_ok=True)

            init_path = tier_dir / f"{tier_name}_init.mp4"
            _run(
                [
                    "ffmpeg",
                    "-y",
                    "-i",
                    source_path,
                    "-map",
                    "0:v:0",
                    "-map",
                    "0:a:0?",
                    "-vf",
                    f"scale={params['width']}:{params['height']}",
                    "-c:v",
                    "libx264",
                    "-b:v",
                    params["vbitrate"],
                    "-c:a",
                    "aac",
                    "-b:a",
                    params["abitrate"],
                    "-movflags",
                    "frag_keyframe+empty_moov+default_base_moof+faststart",
                    "-t",
                    "0.001",
                    str(init_path),
                ]
            )

            segment_pattern = str(tier_dir / f"{tier_name}_%04d.m4s")
            cmd = [
                "ffmpeg",
                "-y",
                "-i",
                source_path,
                "-map",
                "0:v:0",
                "-map",
                "0:a:0?",
                "-vf",
                f"scale={params['width']}:{params['height']}",
                "-c:v",
                "libx264",
                "-b:v",
                params["vbitrate"],
                "-c:a",
                "aac",
                "-b:a",
                params["abitrate"],
            ]
            if keyframe_expr:
                cmd.extend(["-force_key_frames", keyframe_expr])
            cmd.extend(
                [
                    "-f",
                    "segment",
                    "-segment_format",
                    "mp4",
                    "-movflags",
                    "frag_keyframe+empty_moov+default_base_moof",
                ]
            )
            if segment_times:
                cmd.extend(["-segment_times", segment_times])
            cmd.append(segment_pattern)
            _run(cmd)

            segments: list[SegmentInfo] = []
            seg_files = sorted(tier_dir.glob(f"{tier_name}_*.m4s"))
            for seq_num, seg_file in enumerate(seg_files):
                duration_s = ffprobe_duration(seg_file)
                segments.append(
                    SegmentInfo(path=seg_file, seq_num=seq_num, duration_ms=int(duration_s * 1000))
                )

            outputs[tier_name] = TierOutput(init_path=init_path, segments=segments)

        return outputs
