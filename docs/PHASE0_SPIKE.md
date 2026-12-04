# Phase 0 Dependency Spike

Method: `uv pip compile pyproject.toml --extra dev --python-version 3.13 --only-binary :all:` for `--python-platform windows` and `--python-platform linux`. `--only-binary :all:` fails the resolve if any package would need a source build, so a pass means every pinned package has a prebuilt cp313 wheel for that platform. Repeatable with `uv run eliza doctor --deep`.

## Result
Both platforms resolved (239 pins for Windows, 234 for Linux). No source builds. PyTorch is not in the tree.

| Package | Windows pin | Note |
|---|---|---|
| onnxruntime | 1.32.0 | via fastembed; no torch dependency |
| fastembed | 0.9.1 | |
| numpy | 2.5.5 | |
| sqlite-vec | 0.1.9 | resolved; runtime loading still to be proven on Windows (see below) |
| playwright | 1.65.3 | browsers download separately with `playwright install chromium` |
| uiautomation | 2.0.29 | Windows only; pulls comtypes 1.5.0 |
| pywin32 | 312 | Windows only |
| matplotlib | 3.11.2 | |
| lxml / pillow / greenlet | 6.2.1 / 13.0.0 / 3.5.6 | |
| ddgs / primp | 9.16.1 / 2.0.2 | unofficial search; keep behind an interface |
| trafilatura | 2.4.0 | |
| psutil / keyring | 7.2.2 / 25.7.0 | |

## What this does and does not prove
- Proves: wheel availability and a consistent dependency set for Windows cp313.
- Does not prove: that the packages import and run on your Windows 11 machine. Runtime checks that still need a live run on the laptop: `sqlite-vec` extension loading (requires `enable_load_extension` in the Python build), `uiautomation` against a real window, Playwright Chromium install, and `fastembed` model download.
- Unpinned: dependencies are not locked yet. Generate `uv.lock` on the laptop with `uv lock` and commit it.

## Observations
- Starlette now warns that `httpx` in `TestClient` is deprecated in favor of `httpx2`. Harmless today; track for Phase 1 and decide via ADR if the test client dependency changes.
- Node.js must be >= 20.19 for Vite; `eliza doctor` enforces it.

## Fallback
If a required wheel is missing on a later upgrade, run `uv python pin 3.12` and re-run `eliza doctor --deep`. No change to the architecture is needed.
