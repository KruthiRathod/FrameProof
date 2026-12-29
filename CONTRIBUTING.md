# Contributing

FrameProof is an open-source media integrity tool. Do not submit confidential files, copyrighted media, client names, credentials, private project paths, data dumps or third-party assets. Submit only code and synthetic test fixtures you have the right to contribute under the project's MIT license.

Propose one reproducible media-integrity defect or feature at a time. Include the Python and FFmpeg/FFprobe versions, generated synthetic fixture recipe (not private files), expected versus actual machine-readable verdict, test command and limitations. Add a regression test with a minimal original fixture. Keep audio/video quality claims separate from deterministic technical checks, and make operational failures or incomplete evidence explicit. No network dependencies or paid services are needed for the current architecture.

Run:
    python3 -m unittest discover -s tests -v

Review all code and test data for accidental disclosure before opening a pull request. If a contribution introduces third-party code or assets, verify their upstream license and attribution first. A passing regression test supports the checked scope, not a claim that the tool certifies general media quality.
