import hashlib
import io
import json
from fractions import Fraction
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
import wave

from frameproof.cli import AuditError, compare, pcm_summary, video_summary


class UnitTests(unittest.TestCase):
    def test_cli_version(self):
        output = subprocess.check_output([sys.executable, "-m", "frameproof", "--version"])
        self.assertEqual(output.decode().strip(), "frameproof 0.1.0")

    def test_pcm_sample_count_and_hash(self):
        block = bytes([0, 1, 2, 3, 4, 5] * 7)
        actual = pcm_summary(io.BytesIO(block), 8000, 2)
        self.assertEqual(actual["sample_frames_per_channel"], 7)
        self.assertEqual(actual["sha256"], hashlib.sha256(block).hexdigest())

    def test_pcm_truncated_rejected(self):
        with self.assertRaises(AuditError):
            pcm_summary(io.BytesIO(b"abcd"), 8000, 2)

    def test_rational_timing_and_absolute_offset(self):
        a = video_summary(io.BytesIO(b"frame|pts=0\nframe|pts=1000\n"), Fraction(1, 1000))
        b = video_summary(io.BytesIO(b"frame|pts=0\nframe|pts=25\n"), Fraction(1, 25))
        c = video_summary(io.BytesIO(b"frame|pts=50\nframe|pts=75\n"), Fraction(1, 25))
        self.assertEqual(a["effective_pts_sha256"], b["effective_pts_sha256"])
        self.assertNotEqual(a["effective_pts_sha256"], c["effective_pts_sha256"])
        self.assertEqual(a["relative_pts_sha256"], c["relative_pts_sha256"])

    def test_missing_fallback_and_non_frame_rows(self):
        raw = b"frame|pts=0\nside_data|type=test\n\nframe|pts=N/A|best_effort_timestamp=5\nframe|pts=N/A\n"
        result = video_summary(io.BytesIO(raw), Fraction(1, 5))
        self.assertEqual(result["decoded_frame_count"], 3)
        self.assertEqual(result["best_effort_fallback_count"], 1)
        self.assertEqual(result["missing_effective_pts"], 1)

    def test_no_supported_tracks_is_inconclusive(self):
        x = {"video": None, "audio": None}
        self.assertEqual(compare(x, x)[1], 2)

    def test_track_presence_differs(self):
        a = {"video": {}, "audio": None}
        b = {"video": None, "audio": None}
        self.assertEqual(compare(a, b)[1], 1)


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "FFmpeg tools unavailable")
class CLITests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="frameproof-synthetic-")
        self.root = Path(self.temp.name)

    def tearDown(self):
        self.temp.cleanup()

    def cli(self, a, b):
        p = subprocess.run(
            [sys.executable, "-m", "frameproof", str(a), str(b)],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=30,
        )
        self.assertEqual(p.stderr, b"")
        return p.returncode, json.loads(p.stdout)

    def wav(self, name, changed=False, rate=8000, frames=64):
        p = self.root / name
        data = bytearray(frames * 2)
        if changed:
            data[2:4] = b"\x01\x00"  # a single nonmusical sample, no song
        with wave.open(str(p), "wb") as out:
            out.setparams((1, 2, rate, frames, "NONE", "not compressed"))
            out.writeframes(data)
        return p

    def video(self, name, rate=5, color="black", frames=3):
        p = self.root / name
        cmd = [
            "ffmpeg", "-hide_banner", "-v", "error", "-nostdin", "-threads", "1",
            "-f", "lavfi", "-i", f"color=c={color}:s=16x16:r={rate}",
            "-frames:v", str(frames), "-c:v", "ffv1", "-threads", "1",
            "-an", str(p)
        ]
        subprocess.run(cmd, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, timeout=15)
        return p

    def test_exact_audio_and_one_sample_change(self):
        a = self.wav("reference.wav")
        b = self.wav("same.wav")
        c = self.wav("changed.wav", changed=True)
        rc, good = self.cli(a, b)
        self.assertEqual(rc, 0)
        self.assertEqual(good["comparison"]["overall"], "match_within_checked_scope")
        self.assertEqual(good["reference"]["audio"]["sample_frames_per_channel"], 64)
        self.assertEqual(good["reference"]["audio"]["byte_count"], 192)
        rc, bad = self.cli(a, c)
        self.assertEqual(rc, 1)
        self.assertIn("sha256", bad["comparison"]["audio"]["differences"])

    def test_audio_rate_mismatch(self):
        a = self.wav("slow.wav")
        b = self.wav("fast.wav", rate=16000)
        rc, report = self.cli(a, b)
        self.assertEqual(rc, 1)
        self.assertIn("sample_rate_hz", report["comparison"]["audio"]["differences"])

    def test_video_exact_and_cadence_mismatch(self):
        a = self.video("five.mkv", rate=5)
        b = self.video("again.mkv", rate=5)
        c = self.video("ten.mkv", rate=10)
        rc, good = self.cli(a, b)
        self.assertEqual(rc, 0)
        self.assertEqual(good["reference"]["video"]["decoded_frame_count"], 3)
        self.assertFalse(good["comparison"]["video"]["picture_pixels_compared"])
        rc, bad = self.cli(a, c)
        self.assertEqual(rc, 1)
        self.assertIn("effective_pts_sha256", bad["comparison"]["video"]["differences"])

    def test_timing_scope_does_not_claim_pixel_equality(self):
        a = self.video("black.mkv")
        b = self.video("white.mkv", color="white")
        self.assertNotEqual(a.read_bytes(), b.read_bytes())
        rc, report = self.cli(a, b)
        self.assertEqual(rc, 0)
        self.assertFalse(report["comparison"]["video"]["picture_pixels_compared"])

    def test_combined_av_first_tracks_and_count_difference(self):
        v = self.video("picture.mkv")
        a = self.wav("sound.wav")
        combined = self.root / "av.mkv"
        subprocess.run([
            "ffmpeg", "-hide_banner", "-v", "error", "-nostdin", "-threads", "1",
            "-i", str(v), "-i", str(a), "-map", "0:v:0", "-map", "1:a:0",
            "-c", "copy", str(combined)
        ], check=True, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, timeout=15)
        rc, report = self.cli(combined, combined)
        self.assertEqual(rc, 0)
        self.assertEqual(report["comparison"]["audio"]["status"], "match")
        self.assertEqual(report["comparison"]["video"]["status"], "match")
        self.assertEqual(report["reference"]["video"]["stream_index"], 0)
        self.assertEqual(report["reference"]["audio"]["stream_index"], 1)
        self.assertEqual(report["reference"]["audio"]["sample_frames_per_channel"], 64)
        truncated = self.video("two.mkv", frames=2)
        rc, different = self.cli(v, truncated)
        self.assertEqual(rc, 1)
        self.assertIn("decoded_frame_count", different["comparison"]["video"]["differences"])

    def test_invalid_input_errors(self):
        a = self.root / "invalid.bin"
        a.write_bytes(b"not media")
        rc, report = self.cli(a, a)
        self.assertEqual(rc, 2)
        self.assertEqual(report["comparison"]["overall"], "error")

    def test_missing_input_errors(self):
        a = self.root / "missing.bin"
        rc, report = self.cli(a, a)
        self.assertEqual(rc, 2)
        self.assertEqual(report["comparison"]["overall"], "error")
        self.assertNotIn(str(a), json.dumps(report))


if __name__ == "__main__":
    unittest.main()
