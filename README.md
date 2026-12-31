<p align="center">
  <img src="packaging/TranIT.png" width="84" height="84" alt="TranIT mascot icon">
</p>

<h1 align="center">TranIT</h1>

<p align="center">
  A standalone desktop workbench and CLI for translating TV drama, anime, and series subtitles (<code>SRT</code>, <code>VTT</code>, <code>ASS/SSA</code>) with OpenAI-compatible LLMs — built for ~95% lower API cost, cross-episode name &amp; pronoun consistency across any target language, and strict user-rule adherence.
</p>

<p align="center">
  <a href="https://phk00.github.io/TranIT/"><strong>Website</strong></a> ·
  <a href="https://github.com/PHK00/TranIT/releases/latest"><strong>Download Windows Installer &amp; Portable EXE (v1.0.0)</strong></a>
</p>

![TranIT Translate Workbench — Cue Spotting Sheet](docs/screenshots/translate.png)

---

## Interface Overview

### Locked Cross-Episode Glossary & Pair Pronouns
Lock character, place, faction, title, and term spellings plus gender, self-pronouns, polite particles, and directional speaker-to-listener rules across every episode of a series.

![TranIT Glossary and Pronouns](docs/screenshots/glossary.png)

![TranIT Pair Pronouns and Relationships](docs/screenshots/relationships.png)

### Show Rules & Verbatim Custom Instructions
Configure per-show naming style (`Transliterate`, `English`, `Keep original`, `Custom`) and verbatim custom rules without comma splitting.

![TranIT Show Rules](docs/screenshots/rules.png)

### Live Token, Prompt-Cache & Cost Telemetry
Track real API calls, cached vs. uncached input tokens, model shares, and measured cost savings from the built-in usage log.

![TranIT Usage and Cost Telemetry](docs/screenshots/usage.png)

### Provider Pool, Storage Paths & Legacy Importer
Configure masked OpenAI-compatible API keys, token pricing, and one-click migration from legacy `translating.py` show folders.

![TranIT Provider and Setup](docs/screenshots/settings.png)

---

## Key Capabilities

1. **Standalone Desktop Workbench (Installer + Portable)**
   - **Cue Spotting Sheet:** Inspect SMPTE timecodes, source dialogue, live translations, speaker-to-listener pairs, and edit any line inline with instant subtitle re-export.
   - **Glossary & Pronoun Manager:** Lock character/place/faction/term spellings, gender, self-pronouns, polite particles, and directional relationship rules (`Speaker → Listener`) across episodes.
   - **Show Rules Editor:** Configure per-show naming style (`Transliterate`, `English`, `Keep original`, `Custom`) and verbatim line-by-line custom instructions (never comma-split).
   - **Usage & Cost Telemetry:** Daily token volume chart highlighting prompt-cache savings, model breakdown, and measured cost tracking.
   - **Zero-friction Windows packaging:** Ships as a Windows Installer (`TranIT-Setup-x64.exe`), a single-file portable executable (`TranIT-portable-x64.exe`), and a fast-boot portable ZIP.

2. **~85–95% Lower API Cost**
   - **Scene-gap batching (default 30 cues/batch):** Groups full scenes by natural silence gaps instead of cutting every 1–2 lines on camera shots.
   - **Prompt-cache friendly static prefix:** Keeps instructions, user rules, show context, and the episode-scoped glossary in an identical system prefix across batches, paired with Batch-1 cache warmup and sticky API key affinity.
   - **Smart video storyboard mode:** Text-only runs need zero video/FFmpeg. When a video is provided, TranIT stitches up to 6 cue-labeled frames per batch into **1 compact storyboard contact sheet**, delivering visual speaker/action context at ~22x fewer vision tokens than per-cue images.

3. **Universal Cross-Episode Consistency (Any Target Language)**
   - **Pass 0 Glossary & Status Shifts:** Scans the full episode first to lock names, aliases, gender, self-pronouns, and directional pair pronouns (`self`, `address`, `particle`, `forbid_informal`) in `shows/<series>/glossary.json`. Supports evidence-backed mid-series status changes (coronations, promotions, confessions).
   - **Built-in universal pronoun packs:** Works for any target language, with specialized pronoun & politeness auditing for Burmese, Thai, Japanese, Korean, Vietnamese, Chinese, Spanish, French, and German, plus custom per-pair forbidden pronoun rules.
   - **Pass 2 Deterministic Normalization & Surgical Repair:** Auto-fixes forbidden spelling variants at zero token cost and surgically repairs only drifted cues.

---

## Windows App (Installer & Portable)

Download from **GitHub Releases** (or build locally with `.\packaging\build_windows.ps1`):

| Package | Best For | Where Data Is Stored |
| --- | --- | --- |
| `TranIT-Setup-<ver>-x64.exe` | Standard Windows install (Start Menu, Desktop shortcut, optional CLI on `PATH`, clean uninstaller) | Config & shows in `%LOCALAPPDATA%\TranIT`, outputs in `Documents\TranIT\output` |
| `TranIT-<ver>-portable-x64.exe` | Single standalone `.exe` you can drop on a USB drive or any folder | `TranIT_data\` right beside the `.exe` |
| `TranIT-<ver>-portable-x64.zip` | Instant-launch portable folder (`TranIT.exe` + `TranIT-cli.exe` + `portable.marker`) | Directly inside the extracted folder |

---

## Running from Source

Requires Python 3.11+.

```bash
# CLI only
pip install -e .

# Desktop workbench (FastAPI + native WebView2 window)
pip install -e ".[desktop]"

# Optional media/ASR helpers
pip install -e ".[media]"   # Pillow / scene helpers for video storyboard mode
pip install -e ".[asr]"     # faster-whisper local ASR
```

Launch the desktop app or local web UI:

```bash
tranit                    # Native desktop window
tranit-cli ui             # Local browser workbench at http://127.0.0.1:8765
```

---

## CLI Quickstart

### 1. Configure provider endpoint, API keys, and model

```bash
tranit-cli setup
```

Or copy `.env.example` to `api_config.env`.

### 2. Configure show naming style & custom instructions

```bash
tranit-cli show "Magi Sinbad" \
  --source-lang ja \
  --target-lang Burmese \
  --name-style english \
  --add-rule "Keep all proper character names in English alphabet (e.g., Sinbad, Yunan, Esra, Badr) instead of transliterating them."
```

### 3. Translate an episode (text-first or with video storyboard)

```bash
# Optional Pass 0 preview to lock/inspect glossary before translating
tranit-cli translate "Sword and Silence Ep 1.srt" --lang Burmese --source-lang ko --pass0-only

# Translate full episode (auto-uses 6-tile storyboard grids when --video is passed)
tranit-cli translate "Sword and Silence Ep 1.srt" --lang Burmese --source-lang ko --video "Sword and Silence Ep 1.mp4"
```

### 4. Inspect or override locked glossary & pair pronouns

```bash
tranit-cli glossary "Sword and Silence" list
tranit-cli glossary "Sword and Silence" set "Seorabeol" "ဆောရာဘောလ်" --category place --alias "서라벌"
tranit-cli glossary "Sword and Silence" rel "Kim In-mun" "Kim Beop-min" --relation "younger brother" --authority Subordinate --self-pronoun "ကျွန်တော်" --address "နောင်တော်"
```

### 5. Translate a full series folder sequentially

```bash
tranit-cli batch "D:\Shows\Sword and Silence" --lang Burmese --source-lang ko
```

### 6. Migrate a legacy `translating.py` show folder

```bash
tranit-cli migrate "C:\path\to\old\shows\SeriesName" --legacy-output-dir "C:\path\to\old\output\SeriesName"
```

---

## Building the Windows Installer & Portable EXEs Locally

Requires Python 3.12+ with `pyinstaller`, `pywebview`, `Pillow`, and (for the Setup installer) [Inno Setup 6](https://jrsoftware.org/isinfo.php):

```powershell
.\packaging\build_windows.ps1 -Version 1.0.0
```

Built release artifacts are written to `dist\release\`. Pushing a `v*` git tag also triggers `.github/workflows/release-windows.yml` to build and publish all three Windows packages to GitHub Releases automatically.

---

## Architecture

- `subtranslate.web` & `subtranslate.static` — Local FastAPI backend, SSE job streaming, inline cue editing, and zero-build desktop UI
- `subtranslate.desktop` — Native WebView2 window launcher with automatic Portable vs. Installed storage routing and Edge/Chrome app-mode fallback
- `subtranslate.pipeline` — 3-pass orchestrator (`Pass 0 Glossary` → `Pass 1 Batched Translation` → `Pass 2 Audit & Repair`)
- `subtranslate.glossary` — Multilingual cross-episode glossary, pronoun/hierarchy drift auditing, deterministic normalization
- `subtranslate.subtitles` — SRT/VTT/ASS parsing, override-tag protection, secondary alignment, structural verification, atomic export
- `subtranslate.batching` — Scene-gap and split-sentence dialogue batching
- `subtranslate.prompts` — Cache-friendly static system prefix and compact worker payloads
- `subtranslate.client` — Sticky-affinity `KeyPoolManager`, lenient JSON repair, token/cache/cost telemetry
- `subtranslate.media` — Cue-labeled FFmpeg storyboard contact sheets and opt-in Whisper ASR

---

## Credits & License

- Desktop interface craft adapted from **unslop** by Damir Sokolovsky ([@heydamir](https://x.com/heydamir)), licensed under [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/).
- **TranIT** source code is licensed under the [MIT License](LICENSE).
