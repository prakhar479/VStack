import json
import math
import re
import subprocess


def detect_scene_cuts(source_path: str, threshold: float = 0.4) -> list[float]:
    """
    Detect scene cuts using FFmpeg select(scene) + showinfo parsing.
    """
    cmd = [
        "ffmpeg",
        "-i",
        source_path,
        "-vf",
        f"select='gt(scene,{threshold})',showinfo",
        "-vsync",
        "vfr",
        "-f",
        "null",
        "-",
    ]
    result = subprocess.run(cmd, capture_output=True, text=True, check=False)

    timestamps: set[float] = set()
    for line in result.stderr.splitlines():
        if "pts_time:" not in line:
            continue
        match = re.search(r"pts_time:([\d.]+)", line)
        if match:
            timestamps.add(float(match.group(1)))

    return sorted(timestamps)


def get_video_duration(path: str) -> float:
    cmd = [
        "ffprobe",
        "-v",
        "quiet",
        "-print_format",
        "json",
        "-show_format",
        path,
    ]
    result = subprocess.run(cmd, capture_output=True, text=True, check=True)
    payload = json.loads(result.stdout)
    return float(payload["format"]["duration"])


def _fixed_boundaries(total_duration: float, step_s: float = 4.0) -> list[float]:
    if total_duration <= 0:
        return [0.0]
    boundaries = [round(min(step_s * i, total_duration), 3) for i in range(1, math.ceil(total_duration / step_s) + 1)]
    if not boundaries or boundaries[-1] < total_duration:
        boundaries.append(round(total_duration, 3))
    return boundaries


def compute_segment_boundaries(
    cut_timestamps: list[float],
    total_duration: float,
    min_s: float = 2.0,
    max_s: float = 6.0,
) -> list[float]:
    """
    Convert scene cut timestamps to segment boundary end timestamps.
    Produces boundaries in [min_s, max_s] where possible; falls back to forced
    max_s boundaries when no scene cut exists in range.
    """
    if total_duration <= 0:
        return [0.0]

    cuts = sorted(set(t for t in cut_timestamps if 0 < t < total_duration))
    if not cuts:
        return _fixed_boundaries(total_duration, step_s=4.0)

    boundaries: list[float] = []
    last_boundary = 0.0
    i = 0

    while last_boundary < total_duration:
        while i < len(cuts) and cuts[i] <= last_boundary:
            i += 1

        chosen: float | None = None
        j = i
        while j < len(cuts):
            delta = cuts[j] - last_boundary
            if delta < min_s:
                j += 1
                continue
            if delta <= max_s:
                chosen = cuts[j]
                i = j + 1
            break

        if chosen is None:
            forced = min(last_boundary + max_s, total_duration)
            if forced <= last_boundary:
                break
            boundaries.append(round(forced, 3))
            last_boundary = forced
            continue

        boundaries.append(round(chosen, 3))
        last_boundary = chosen

    if not boundaries or boundaries[-1] < total_duration:
        boundaries.append(round(total_duration, 3))

    # Drop accidental duplicates while preserving order.
    deduped: list[float] = []
    for b in boundaries:
        if not deduped or abs(deduped[-1] - b) > 1e-6:
            deduped.append(b)
    return deduped


__all__ = [
    "compute_segment_boundaries",
    "detect_scene_cuts",
    "get_video_duration",
]
