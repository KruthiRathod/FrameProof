# FrameProof — local media integrity QA

A small, read-only command-line utility for checking whether a reference and a candidate retain equivalent decoded audio and video timing. It is designed for repeatable editorial, restoration and transcoding checks: sound can unexpectedly change, or a picture stream can gain/lose/reorder frames during conversion even when a file plays.

**Version 0.1.0:** an initial release candidate. The local synthetic tests cover the declared scope. Real-world edge cases and future CI runs may uncover additional limitations.

## Requirements and quick start

Python 3.10+ and FFmpeg/FFprobe on PATH. No third-party Python packages, credentials, cloud services or network connection are needed to run directly from source. Local release validation uses Python 3.12 and FFmpeg 7.1; CI is configured to test Python 3.10 and 3.12. A hosted CI run is not claimed until it executes. Start from the repository directory.

    python3 -m frameproof --version
    python3 -m frameproof reference.mov candidate.mov > comparison.json

If you already have a suitable Python build environment, the optional local package provides the same `frameproof` console command. The project is not represented as published to a package registry.

Use existing local files that you have permission to inspect. Source files are never written. The command restricts FFmpeg to local file/pipe protocols. Like any media decoder, do not run it on untrusted files in a sensitive process or filesystem. The JSON report goes to standard output. The two input paths are not serialized into the report; check metadata before sharing reports about private media.

### What it checks

- First audio stream: decoded signed little-endian interleaved PCM24 byte SHA-256, rate, channels, sample-frame count per channel, channel-layout equality when both headers supply it. Equal hashes alone are insufficient without rate/channel metadata.
- First video stream: actual decoded frame count, coded dimensions, effective presentation timestamps (PTS, or decoder best-effort timestamp if missing). Rational timestamp hashing compares timing across different stream time bases without float rounding. Separate relative timestamp hash helps diagnose a constant clock offset. Duplicate/backward timestamp counts and missing/fallback counts are reported.
- Both tracks: presence/absence, checked fields, individual and overall verdict, decoding tool versions. Actual decoding errors or missing timestamps are not quietly marked as a match.

Exit codes: 0 means match within checked scope; 1 means a difference was found; 2 means an error or inconclusive result. A signal interruption returns 130. A matching audio-only or video-only file can pass its available scope; absent tracks on both sides are explicitly reported as absent, not verified.

### Important limits

**A timing match is NOT a pixel match.** This tool does not compare picture pixels, original compressed bytes, codec equivalence, visual quality, audible intelligibility, visual action, A/V subjective sync, or all stream metadata. Canonical decoded PCM24 may lose precision above 24 bits; decoding is affected by encoder delay/priming and decoder version. It reports first-stream header rate/channel layout, not midstream audio format changes. Missing layout is reported as unchecked, not assumed. Decoder-derived best-effort timestamps are disclosed; they do not establish exact original packet timestamps.

This implementation reads streams incrementally; it doesn't hold a full audio track in memory. FFprobe metadata is bounded at 1 MiB, temporary tool diagnostics are discarded. Long inputs may still take CPU/time; there is no automatic global runtime deadline. A media file with a stream count or error that this tool cannot safely interpret must remain unverified.

## Reproducible tests (offline)

    python3 -m unittest discover -s tests -v

The integration tests create tiny temporary WAV (silence and a single distinct sample) and 16×16 black-frame lossless FFV1 video fixtures, with the supplied FFmpeg. They test equal decoded media, sample differences, rate/cadence/frame-count changes, combined A/V track selection, missing/corrupt inputs and explicit timing-only matches despite different video pixels. Unit tests check exact rational timestamp behavior, sample alignment, missing/fallback records and empty track handling. Integration tests skip if FFmpeg tools are unavailable; that skip is not a successful integration test.

No test includes music, user footage, personal data or third-party media. All fixtures are generated locally and removed with their temporary directory. No external network, accounts, paid tooling or API keys.

## Development

See [CONTRIBUTING.md](CONTRIBUTING.md). FrameProof is released under the [MIT License](LICENSE). Source and tests are deliberately small to make error behavior reviewable. A future contributor might add optional decoded video pixel hashes with an explicit canonical format, multiple stream selection, source sample-format/packet parity, or deterministic A/V offset diagnostics. These are **not yet implemented**. No adoption, endorsement, pixel-equality or full media certification is implied by this version.
