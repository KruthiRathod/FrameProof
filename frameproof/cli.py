"""Compare decoded PCM and decoded video presentation timestamps, not picture pixels."""

from __future__ import annotations

import argparse
from fractions import Fraction
import hashlib
import json
from pathlib import Path
import subprocess
import tempfile
from typing import BinaryIO, Callable, TypeVar

from . import __version__

T = TypeVar("T")
CHUNK = 1024 * 128
MISSING = {None, "", "N/A", "unknown"}
LIMITATIONS = [
    "Video comparison verifies decoded frame count and effective presentation timestamps only; it never compares picture pixels.",
    "Audio hashes are of FFmpeg-decoded little-endian signed PCM24, not source packet bytes, and may discard precision beyond 24 bits.",
    "Only the first video stream and first audio stream are inspected; other streams, metadata, video/color quality and subjective audio quality are not certified.",
    "Rate, channel count and layout are stream-header metadata; changing parameters within a stream are not separately audited.",
    "If an actual PTS is absent, the best-effort decoded timestamp may be used and its count is reported; missing effective timestamps are inconclusive.",
    "Container timestamps, encoder priming and FFmpeg decoding/version differences may legitimately affect results. Pin tool versions when byte reproducibility matters.",
]


class AuditError(RuntimeError):
    """The input or an external tool could not support this audit."""


def checked_file(value: str) -> Path:
    try:
        path = Path(value).expanduser().resolve(strict=True)
    except OSError as exc:
        raise AuditError("input could not be resolved as a local file") from exc
    if not path.is_file():
        raise AuditError("input is not a regular local file")
    return path


def normalized_fraction(value: str, label: str) -> Fraction:
    try:
        result = Fraction(value)
    except (ValueError, ZeroDivisionError, TypeError) as exc:
        raise AuditError(f"invalid {label}") from exc
    if result <= 0:
        raise AuditError(f"invalid {label}")
    return result


def positive_int(value: object, label: str) -> int:
    try:
        n = int(value)  # ffprobe may emit a string or integer
    except (ValueError, TypeError) as exc:
        raise AuditError(f"missing or invalid {label}") from exc
    if n <= 0:
        raise AuditError(f"missing or invalid {label}")
    return n


def timestamp(value: str | None) -> int | None:
    if value in MISSING:
        return None
    try:
        return int(value)
    except (TypeError, ValueError) as exc:
        raise AuditError("invalid decoded timestamp") from exc


def tool_version(executable: str) -> str:
    try:
        p = subprocess.run(
            [executable, "-version"], stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=False, timeout=15
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise AuditError(f"could not start or query {Path(executable).name}") from exc
    if p.returncode or not p.stdout:
        raise AuditError(f"could not query {Path(executable).name} version")
    # First version line only; do not include the build configuration or working paths.
    return p.stdout.decode("utf-8", errors="replace").splitlines()[0]


def stream_command(args: list[str], consume: Callable[[BinaryIO], T], stage: str) -> T:
    """Read incrementally; send diagnostics to a temporary file to avoid pipe deadlock."""
    with tempfile.TemporaryFile() as err:
        try:
            process = subprocess.Popen(
                args, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=err,
                shell=False
            )
        except OSError as exc:
            raise AuditError(f"could not start {stage}") from exc
        assert process.stdout is not None
        try:
            result = consume(process.stdout)
            process.stdout.close()
            code = process.wait()
        except BaseException:
            process.kill()
            process.stdout.close()
            process.wait()
            raise
        # With -v error, nonempty stderr is itself reason not to certify a decode.
        err.seek(0, 2)
        diagnostic_bytes = err.tell()
        if code or diagnostic_bytes:
            raise AuditError(f"{stage} reported an error (exit={code}); no partial result certified")
        return result


def probe_streams(path: Path, ffprobe: str) -> list[dict]:
    entries = (
        "stream=index,codec_type,codec_name,sample_rate,channels,channel_layout,"
        "width,height,pix_fmt,time_base,avg_frame_rate,r_frame_rate"
    )
    args = [
        ffprobe, "-v", "error", "-protocol_whitelist", "file,pipe",
        "-show_entries", entries, "-of", "json", str(path)
    ]
    def read(stream: BinaryIO) -> list[dict]:
        # Stream metadata is small for ordinary media. Reject pathological responses.
        raw = stream.read(1024 * 1024 + 1)
        if len(raw) > 1024 * 1024:
            raise AuditError("stream metadata exceeds 1 MiB limit")
        try:
            data = json.loads(raw)
        except (ValueError, UnicodeError) as exc:
            raise AuditError("invalid stream-metadata response") from exc
        streams = data.get("streams")
        if not isinstance(streams, list) or not all(isinstance(s, dict) for s in streams):
            raise AuditError("stream metadata is missing")
        return streams
    return stream_command(args, read, "stream metadata probe")


def pcm_summary(stream: BinaryIO, sample_rate: int, channels: int) -> dict:
    digest = hashlib.sha256()
    size = 0
    for block in iter(lambda: stream.read(CHUNK), b""):
        digest.update(block)
        size += len(block)
    stride = 3 * channels
    if size % stride:
        raise AuditError("decoded PCM length is not a whole interleaved sample frame")
    return {
        "format": "signed_24bit_little_endian_interleaved",
        "sample_rate_hz": sample_rate, "channels": channels,
        "sample_frames_per_channel": size // stride,
        "byte_count": size, "sha256": digest.hexdigest(),
    }


def inspect_audio(path: Path, stream: dict, ffmpeg: str) -> dict:
    rate = positive_int(stream.get("sample_rate"), "audio sample rate")
    channels = positive_int(stream.get("channels"), "audio channel count")
    index = int(stream["index"])
    args = [
        ffmpeg, "-hide_banner", "-v", "error", "-nostdin", "-xerror",
        "-threads", "1", "-protocol_whitelist", "file,pipe",
        "-i", str(path), "-map", f"0:{index}", "-vn", "-sn", "-dn",
        "-c:a", "pcm_s24le", "-threads", "1", "-f", "s24le", "pipe:1"
    ]
    data = stream_command(args, lambda s: pcm_summary(s, rate, channels), "PCM decode")
    data.update(
        codec=stream.get("codec_name"), stream_index=index,
        channel_layout=stream.get("channel_layout")
    )
    return data


def video_summary(stream: BinaryIO, time_base: Fraction) -> dict:
    """Hash exact rational seconds, so identical timing may compare across time bases."""
    absolute = hashlib.sha256()
    relative = hashlib.sha256()
    first = last = previous = None
    count = missing = fallback = duplicates = backwards = 0
    for raw in stream:
        try:
            parts = raw.decode("utf-8").rstrip("\r\n").split("|")
        except UnicodeError as exc:
            raise AuditError("invalid frame-metadata encoding") from exc
        # ffprobe can append side-data sections/blank lines. Count frame records only.
        if not parts or parts[0] != "frame":
            continue
        fields = dict(p.split("=", 1) for p in parts[1:] if "=" in p)
        value = timestamp(fields.get("pts"))
        if value is None:
            value = timestamp(fields.get("best_effort_timestamp"))
            if value is not None:
                fallback += 1
        count += 1
        if value is None:
            missing += 1
            absolute.update(b"missing\n")
            relative.update(b"missing\n")
            previous = None
            continue
        current = time_base * value
        if previous is not None:
            duplicates += int(current == previous)
            backwards += int(current < previous)
        previous = current
        if first is None:
            first = current
        last = current
        absolute.update(f"{current}\n".encode("ascii"))
        relative.update(f"{current-first}\n".encode("ascii"))
    return {
        "decoded_frame_count": count,
        "effective_pts_sha256": absolute.hexdigest(),
        "relative_pts_sha256": relative.hexdigest(),
        "first_effective_pts_seconds": str(first) if first is not None else None,
        "last_effective_pts_seconds": str(last) if last is not None else None,
        "missing_effective_pts": missing,
        "best_effort_fallback_count": fallback,
        "adjacent_duplicate_pts": duplicates,
        "adjacent_backwards_pts": backwards,
    }


def inspect_video(path: Path, stream: dict, ffprobe: str) -> dict:
    base = normalized_fraction(stream.get("time_base"), "video time base")
    index = int(stream["index"])
    args = [
        ffprobe, "-v", "error", "-threads", "1",
        "-protocol_whitelist", "file,pipe",
        "-select_streams", str(index), "-show_frames",
        "-show_entries", "frame=pts,best_effort_timestamp",
        "-of", "compact=p=1:nk=0", str(path)
    ]
    data = stream_command(args, lambda s: video_summary(s, base), "decoded video timing probe")
    data.update(
        stream_index=index, codec=stream.get("codec_name"), time_base=str(base),
        pixel_format=stream.get("pix_fmt"), width=stream.get("width"),
        height=stream.get("height"), avg_frame_rate=stream.get("avg_frame_rate")
    )
    return data


def inspect(path: Path, ffmpeg: str, ffprobe: str) -> dict:
    streams = probe_streams(path, ffprobe)
    audio = next((s for s in streams if s.get("codec_type") == "audio"), None)
    video = next((s for s in streams if s.get("codec_type") == "video"), None)
    return {
        "audio": inspect_audio(path, audio, ffmpeg) if audio else None,
        "video": inspect_video(path, video, ffprobe) if video else None,
        "other_audio_streams": max(0, sum(s.get("codec_type") == "audio" for s in streams) - 1),
        "other_video_streams": max(0, sum(s.get("codec_type") == "video" for s in streams) - 1),
    }


def compare_audio(left: dict, right: dict) -> dict:
    fields = ("sample_rate_hz", "channels", "sample_frames_per_channel", "sha256")
    differences = [k for k in fields if left[k] != right[k]]
    layouts_known = left["channel_layout"] not in MISSING and right["channel_layout"] not in MISSING
    if layouts_known and left["channel_layout"] != right["channel_layout"]:
        differences.append("channel_layout")
    empty = not left["sample_frames_per_channel"] or not right["sample_frames_per_channel"]
    return {
        "status": "different" if differences else "inconclusive" if empty else "match",
        "differences": differences,
        "channel_layout_checked": layouts_known,
        "scope": "decoded_pcm24",
    }


def compare_video(left: dict, right: dict) -> dict:
    fields = ("decoded_frame_count", "width", "height")
    differences = [k for k in fields if left[k] != right[k]]
    incomplete = (
        not left["decoded_frame_count"] or not right["decoded_frame_count"]
        or left["missing_effective_pts"] or right["missing_effective_pts"]
    )
    if not incomplete and left["effective_pts_sha256"] != right["effective_pts_sha256"]:
        differences.append("effective_pts_sha256")
    return {
        "status": "different" if differences else "inconclusive" if incomplete else "match",
        "differences": differences,
        "scope": "decoded_frame_count_dimensions_and_effective_pts_only",
        "relative_timing_matches": (
            None if incomplete else left["relative_pts_sha256"] == right["relative_pts_sha256"]
        ),
        "picture_pixels_compared": False,
    }


def compare(left: dict, right: dict) -> tuple[dict, int]:
    result = {}
    for track, checker in (("audio", compare_audio), ("video", compare_video)):
        a, b = left[track], right[track]
        if a is None and b is None:
            result[track] = {"status": "not_present", "differences": []}
        elif a is None or b is None:
            result[track] = {"status": "different", "differences": ["track_presence"]}
        else:
            result[track] = checker(a, b)
    statuses = {item["status"] for item in result.values()}
    if "different" in statuses:
        result["overall"] = "different"
        return result, 1
    if "inconclusive" in statuses or "match" not in statuses:
        result["overall"] = "inconclusive"
        return result, 2
    result["overall"] = "match_within_checked_scope"
    return result, 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="frameproof", description="Read-only local comparison of decoded PCM and video timing."
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    parser.add_argument("left", help="reference local media file")
    parser.add_argument("right", help="candidate local media file")
    parser.add_argument("--ffmpeg", default="ffmpeg", help="FFmpeg executable (default: ffmpeg)")
    parser.add_argument("--ffprobe", default="ffprobe", help="FFprobe executable (default: ffprobe)")
    args = parser.parse_args(argv)
    report: dict = {"schema_version": 1, "limitations": LIMITATIONS}
    try:
        a, b = checked_file(args.left), checked_file(args.right)
        report["tools"] = {"ffmpeg": tool_version(args.ffmpeg), "ffprobe": tool_version(args.ffprobe)}
        report["reference"] = inspect(a, args.ffmpeg, args.ffprobe)
        report["candidate"] = inspect(b, args.ffmpeg, args.ffprobe)
        report["comparison"], status = compare(report["reference"], report["candidate"])
    except (AuditError, OSError, KeyError, ValueError, TypeError) as exc:
        # No absolute input paths, private filenames or uncontrolled decoder stderr in JSON.
        report["comparison"] = {"overall": "error"}
        report["error"] = str(exc) if isinstance(exc, AuditError) else "invalid media metadata or local I/O failure"
        status = 2
    except KeyboardInterrupt:
        report["comparison"] = {"overall": "cancelled"}
        status = 130
    print(json.dumps(report, indent=2, sort_keys=True))
    return status
