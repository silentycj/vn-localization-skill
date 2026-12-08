# Changelog / 版本迭代记录

All notable changes to the **vn-localization** skill are documented in this file.

---

## [1.2.11] - 2026-12-08

### Added & Improved
- **Smart Global `503` / Reset-Surge Overload Detector & Fast Circuit Breaker (`scripts/key_quota_manager.py`, `scripts/api_translate_wave.py`, `scripts/api_retry_blocked.py`)**:
  - Added Pacific Time reset-surge window detection (`pt_reset_window_info`: `00:00–02:00 PT`, i.e., `16:00–18:00` Beijing PST / `15:00–17:00` PDT) and zero-RPD control-plane probe (`probe_control_plane` via `GET /v1beta/models/<model>`) in `key_quota_manager.py`.
  - Added `QuotaManager.record_overload` (`--max-overload`, default `4`): applies short `15s` per-pool cooldowns on `HTTP 408/499/500/502/503/504/529`, `TimeoutError`, `RemoteDisconnected`, `IncompleteRead`, and `SSLError`, and once `>= 3` distinct pools fail consecutively, compares control-plane reachability against `generateContent` failure to classify **`DAILY_RESET_SURGE_OVERLOAD`** (Google AI Studio free-tier `gemini-4-hydrogen` inference queue saturated during daily reset peak), **`UPSTREAM_503_QUEUE_OVERLOAD`**, or **`NETWORK_OR_ENDPOINT_UNREACHABLE`**—halting the entire wave immediately without retrying remaining keys or burning silent upstream RPD.
  - Added `key_quota_manager.py probe [--ping] [--timeout 25]` CLI subcommand and surfaced active reset-surge window & recent `[Upstream Health Warning]` in `key_quota_manager.py status`.
  - Added adaptive per-request HTTP read timeout (`--timeout 0` auto: `75s` for `LOW`, `120s` for `MEDIUM`, `180s` for `HIGH`, capped at `90s` during the `00:00–02:00 PT` reset surge) instead of hardcoded `240s` stalls across all thinking levels.
- **Complete 12-Class External API Fault Intelligence & Auto-Heal (`scripts/key_quota_manager.py`, `scripts/api_translate_wave.py`, `SKILL.md`, `README.md`)**:
  - Added immediate global fatal halt (`record_fatal_halt`) for `HTTP 404` (`MODEL_NOT_FOUND`) and `HTTP 400` unsupported exit IP (`UNSUPPORTED_REGION_IP`), fast fail on parameter `HTTP 400` (`http_400_bad_request`), and richer `HTTP 403` invalidation sub-reasons (`LEAKED_KEY`, `SERVICE_DISABLED`, `FREE_TIER_UNAVAILABLE`).
  - Added `RECITATION` and `IMAGE_SAFETY` to safety `finishReason` handling, and automatic **`MAX_TOKENS` output-truncation recovery** (detects `finishReason == "MAX_TOKENS"` before `json.loads`, steps down `thinkingLevel -> LOW`, and retries once cleanly).
  - Reset `503` overload streak on fast content-safety / `MAX_TOKENS` responses so content refusals never trigger false `503` overload halts.

### Fixed
- **Prevented `503`/Timeout Single Lines From Being Misclassified as `hard_blocked` (`scripts/api_retry_blocked.py`)**:
  - Added `_is_non_content_halt_or_transient` so `HTTP 5xx`/`503`, timeouts, `RemoteDisconnected`, `IncompleteRead`, and global halt errors never bisect batches in `--dedup --strategy binary` mode and never permanently tag `len == 1` slices as `hard_blocked`.

---

## [1.2.10] - 2026-12-07

### Fixed & Improved
- **Auto-Invalidate `HTTP 401` (`UNAUTHENTICATED` / `ACCESS_TOKEN_TYPE_UNSUPPORTED`) Keys (`scripts/api_translate_wave.py`, `scripts/key_quota_manager.py`)**:
  - Added `401` to permanent key invalidation in both `api_translate_wave.py` (`translate_lines`) and `key_quota_manager.py` (`check-models`), preventing revoked/malformed keys with `0/20` remaining RPD from being repeatedly selected first and poisoning every batch in a wave.
- **Idle-429 Daily Exhaustion Auto-Promotion (`scripts/key_quota_manager.py`)**:
  - Tracked `consec_429_idle` per pool/model: when a key receives `>= 3` consecutive `429` responses while its sliding 60s window has `0` prior calls (`RPM == 0`, ruling out local burst limits), it is automatically promoted to `daily_exhausted = True` (`Daily/Project 429 (3x idle 429)`) for the rest of the Pacific Time day—eliminating endless 22s retry loops on newer Google `429` payloads that omit `PerDay` details.
- **Live Streaming, Incremental `skipped_chunks.json` Flush & `--max-consec-429` Circuit Breaker (`scripts/api_translate_wave.py`)**:
  - Replaced blocking `pool.map` with `as_completed` so every finished packed request prints `[OK]/[SKIP]/[ERR]` immediately (`flush=True`) and flushes `skipped_chunks.json` incrementally, and added `--max-consec-429` (default `6`) fast halt on consecutive quota failures.
- **Comma-Separated Multi-Key Selector (`scripts/key_quota_manager.py`)**:
  - Enhanced `_matches_key_selector` to support comma-separated key lists (`--key 10,11` or `--key "#9,#10"`) in both `reset` and `set-limit`, allowing selective re-enabling of fixed keys without touching other known-invalid keys.
- **External Key Troubleshooting Guide (`SKILL.md`, `README.md`)**:
  - Documented root causes & fixes for `HTTP 401`, `HTTP 403` (`free tier is not available for this project` — EEA/UK/Switzerland GDPR restriction, missing Google Account DOB/age verification, Workspace/Education accounts), and brand-new keys returning instant `429` (shared quota inside an already-exhausted GCP Project -> create a fresh GCP Project first).

---

## [1.2.9] - 2026-12-06

### Added & Improved
- **Zero-Cost Partial TM Fill & Identical-Kanji Auto-Clear (`scripts/sync_recall_tm.py`)**:
  - Added `--include-skipped` (allows TM-filling chunks listed in `skipped_chunks.json` and removes them on fill) and `--partial-fill` (writes all TM-matched + non-JP lines across partially matching recall chunks immediately into `chunks_out/` and records only contiguous unmatched JP runs as `tm_unmatched` in `safety_blocked_segments.json`, saving ~75%–90% of recall API calls).
  - Enhanced `--recover-blocked` to auto-clear identical-Kanji / zero-Kana Chinese words (e.g., `「消毒」`, `表情。`, `尿道。`) instead of leaving them as false-positive blocked entries.
- **5-Stage Anti-Refusal Retry Pipeline (`scripts/api_retry_blocked.py`, `SKILL.md`, `README.md`)**:
  - Added `--dedup` mode for `--mode blocked`: deduplicates all remaining blocked/unmatched lines across main story & Recollection by `(name, message)`, translates each unique line once (with dynamic per-batch glossary pruning), and atomically fans out every recovered line to ALL matching `(chunk, idx)` slots.
  - Added `--strategy binary` (`O(log N)` bisection of safety-refused batches instead of linearly shattering safe neighbors into fixed micro-slices), `hard_blocked` tagging for single-line hard refusals (`--include-hard-blocked` to override), and explicit opt-in `--google-fallback` (only when authorized by the user; strips `[・・/text]` emphasis-dot markup cleanly, preserves `「」` quotes & `name_map`, and fans out to all slots).
  - Documented wrapping `await agent(...)` inside `try/except Exception` within `async def` helpers under `run_workflow` `parallel()` so one safety refusal never cancels sibling agents, plus unified multi-project `--state-file` quota tracking and recognizing true upstream daily exhaustion when `503`/dropped calls deplete real Google RPD.
- **Non-GBK Unicode Folder Path Fix, Pre-OEP `LangID` Hook & `.patch` BSS Tail (`SKILL.md`)**:
  - Documented fixing `初期起動エラー 1 / ファイルが開けません err 00` on Simplified Chinese Windows (`CP936`) when a Japanese folder contains non-GBK characters like `・` (U+30FB -> `'?'`): lock exact Unicode cwd via `GetModuleFileNameW` + `SetCurrentDirectoryW` in `EntryStub`, and hook `GetCurrentDirectoryA` -> `"."` / `GetModuleFileNameA(NULL)` -> `".\\<exe>"` only when the ANSI string contains `'?'` (`0x3F`).
  - Documented pre-CRT IAT `GetSystemDefaultLangID`/`GetUserDefaultUILanguage` -> `0x0411` patching on unencrypted CSystem EXEs (neutralizing all 4 `LangID` garble fields at constructor root) and `.patch` `VirtualSize` BSS tail placement for compact EXE size (~11 KB raw overhead).

### Fixed
- **False-Positive Translated Emphasis-Dot Warning (`scripts/audit_scripts.py`)**:
  - Updated `RUBY_RE` check so `[・・/base]` emphasis-dot markup only warns when `base` still contains Japanese Kana (`KANA_RE`), eliminating false warnings on properly translated Chinese emphasis dots like `[・・/灌肠]` and `[・・/那里]`.

---

## [1.2.8] - 2026-12-06

### Fixed & Improved
- **Incremental Per-Slice Persistence & Consecutive-429 Circuit Breaker in `api_retry_blocked.py`** ([`scripts/api_retry_blocked.py`](./scripts/api_retry_blocked.py), [`SKILL.md`](./SKILL.md), [`README.md`](./README.md)):
  - Rewrote `api_retry_blocked.py` to flush every completed slice atomically (`chunks_out/<chunk>` + `safety_blocked_segments.json/.txt`) immediately under a thread lock as soon as each future completes—eliminating data loss when a long retry run is interrupted or cancelled mid-batch, and making `check_progress.py` reflect live slice-by-slice progress.
  - Added `--max-consec-429` (default `4`) circuit breaker: halts submitting/executing remaining slices immediately after `N` consecutive `quota_429` failures (e.g., when only one exhausted key remains above `--reserve-rpd`), while keeping all unattempted slices pre-seeded and preserved safely in `safety_blocked_segments.json`.

---

## [1.2.7] - 2026-12-05

### Added
- **10-Minute Heartbeat Progress Report Rule** ([`SKILL.md`](./SKILL.md), [`README.md`](./README.md)):
  - Added mandatory 10-minute heartbeat reporting (`schedule(DurationSeconds=600, TimerCondition=<task_id>)`) for long-running background translation waves: automatically runs `check_progress.py` (and `key_quota_manager.py status` for external API waves), reports status to the user every 10 minutes even if no new chunks landed (triggering the 429 stall guard across consecutive stalled intervals), and auto-cancels early as soon as the task finishes.

---

## [1.2.6] - 2026-12-05

### Added & Documented
- **AlphaROM / Disk-Encrypted CSystem Proxy Architecture** ([`SKILL.md`](./SKILL.md), [`references/engine_and_patching.md`](./references/engine_and_patching.md)):
  - Documented building an RWX-`.data` (`0xE0000060`) complete-export 32-bit `version.dll` proxy for disk-encrypted EXEs (e.g. *Fuka no Nuregoku* `fuka.exe`), handling both 5-byte `8B FF 55 8B EC` and 6-byte `FF 25 [mem32]` (`user32!ShowWindow`) prologues, deferring in-memory `.text` patching to first `Hook_EnumFontFamiliesExA`, dumping decrypted `.text` once via `ReadProcessMemory` for offline analysis, using `UiLocalizerThread` for encrypted `.rsrc` title/menu localization, and avoiding global `kernel32` codepage hooks under Chinese folder paths.
- **TinkerBell / CSystem 4-Field `LangID` Garble Trap** ([`SKILL.md`](./SKILL.md), [`references/engine_and_patching.md`](./references/engine_and_patching.md)):
  - Documented the 4 anti-non-Japanese-locale struct fields (`[esi+0x8A4]`, `[esi+0x8A8]`, `[esi+0x8AC]`, `[esi+0xCFC]`) that inject a `+13 (0x0D)` low-byte XOR shift on Simplified Chinese Windows (`0x0804` vs `0x0411`), why constructor-only patching fails (constructors execute *before* `EnumFontFamiliesExA`, shifting the error from `+13` to `+17`), and the read-site patching solution (`0`, `0`, `1`, `-1 / 0xFF`).
- **Hand-Assembled x86 Proxy Hook Zero-Crash Checklist** ([`references/engine_and_patching.md`](./references/engine_and_patching.md)):
  - Documented 5 real runtime crash/rendering pitfalls: using PE-resolved `iat_MultiByteToWideChar` directly (preventing `call [0]`), mandatory `disp32` encoding for stack offsets `>= 0x80` and post-push offset verification (`ggo_call4x` `+0x84`, `TCM_INSERTITEMA` `hWnd` `+0x82C`), replacing raw `rel8` jumps with symbolic `a.jcc` labels, checking `3B` vs `39` `cmp` direction in 4×4 downsample loops (preventing blank glyphs), and handling `EM_REPLACESEL` / `SetDlgItemTextA` / `("?????", "取消")`.
- **Unpack Piping Hazard, Partial-Build Safety & API 429 Stall Guard** ([`SKILL.md`](./SKILL.md), [`references/engine_and_patching.md`](./references/engine_and_patching.md), [`README.md`](./README.md)):
  - Documented never piping `CSystemArc.exe unpack`/`pack` into PowerShell `Select-Object -First` (kills process mid-unpack, truncating `Arc04.dat` and causing `0xC0000417`).
  - Documented skipping untouched JSON files during mid-translation partial builds and cancelling stuck external API waves when all keys spin on `Rate 429` with `0` completed chunks for 20–30 minutes (syncing recall TM, repacking, and waiting for `00:00 PT`).

---

## [1.2.5] - 2026-12-01

### Fixed & Improved
- **Windows Quota State Atomic Replace Retry** ([`scripts/key_quota_manager.py`](./scripts/key_quota_manager.py)):
  - Added retry-with-backoff on `PermissionError` (`[WinError 5]`) during `os.replace(tmp, state_path)` in `_save_unlocked` (with direct-write fallback), preventing transient Windows file-lock races from aborting API waves or split retries.
- **Standalone `work/<title>` Layout Support in Script Audit** ([`scripts/audit_scripts.py`](./scripts/audit_scripts.py)):
  - Extended `resolve_paths` and `find_csystem_arc` to resolve `work/<title>/gt_project` and `work/CSystemArc.exe` directly so full 185-file `.a0` binary audits run cleanly on multi-title workspaces (e.g., *Shin Inyouchuu Bonus Scenario 1*).
- **Dynamic Thinking-Level & Main-First Recall Retry Guidance** ([`SKILL.md`](./SKILL.md), [`README.md`](./README.md)):
  - Documented stepping down `thinkingLevel` (`HIGH -> MEDIUM -> LOW`) and `concurrency` (`4 -> 2 -> 1`) under free-tier `429 (RPM/TPM)` pressure and for `sub_size <= 20` split retries.
  - Documented main-story-first split-retry ordering paired with `sync_recall_tm.py --recover-blocked` before and after recall retries, plus launching Windows GUI verification tests with `BypassSandbox: true` to avoid AppContainer `Illegal System DLL Relocation` errors.

---

## [1.2.4] - 2026-11-24

### Added & Documented
- **2017+ CSystem D2D/DWrite/GDI Variant & `data/` Subfolder Layout** ([`SKILL.md`](./SKILL.md), [`references/engine_and_patching.md`](./references/engine_and_patching.md)):
  - Documented newer CSystem titles (e.g., *Shin Inyouchuu*) that omit `render.dll` and `GetGlyphOutlineA` in favor of `d2d1.dll` / `DWrite.dll` / `GdiPlus.dll` / `ExtTextOutA`: hook `MultiByteToWideChar` (`CodePage` `0`/`1`/`932`, `cbMultiByte == -1`) via `DecodeSjisExtToUtf16`, hook `LoadMenuW` / `FindResourceW` / `FindResourceExW` for Unicode MFC UI resources, and guard `lpString == NULL || c == 0` in `Hook_ExtTextOutA` / `Hook_DrawTextA` / `Hook_DrawTextExA` (with exact `[esp+0x0C]` / `[esp+0x10]` `wbuf` stack offsets).
  - Documented flattening `data/` subfolder rips (`Arc05.dat`/`Arc05a.dat`/`Arc06.dat`/`media/`) into a single link-free portable directory (avoiding NTFS hardlinks/junctions) so the output works cleanly across drives and PCs.
- **Default API Key Priority, Google Translate Fallback & GitHub Sync Convention** ([`SKILL.md`](./SKILL.md), [`README.md`](./README.md)):
  - Documented prioritizing external API key scripts (`api_translate_wave.py` / `api_retry_blocked.py`) when a `--keys-file` is provided (and asking the user before falling back to IDE quota if unavailable).
  - Documented using a post-processed Google Translate (`translate.googleapis.com`) fallback (preserving `\r\n` and `name_map`) exclusively for the tiny fraction of lines still blocked after fine-grained `retry_blocked.py` slicing when 100% coverage is requested.
  - Documented that any skill update pushed to GitHub must update `SKILL.md`, `CHANGELOG.md`, and `README.md` together.

- **EXE & Runtime Verification Checklist** ([`SKILL.md`](./SKILL.md)):
  - Added explicit runtime verification steps for localized menu bars (`LoadMenuW`), `#32770` Config dialog controls (`SysTabControl32` / `ComboBox` / `Edit` mojibake checks), Story & Recollection entry, and Windows Application Event Log (`0xc0000409` / `0xe06d7363`) inspection.

---

## [1.2.3] - 2026-11-22

### Fixed & Documented
- **CSystem `EnumFontFamiliesExA` Callback & CRT `0xc0000417` Guard** ([`references/engine_and_patching.md`](./references/engine_and_patching.md)):
  - Documented patching the CSystem `EnumFontFamiliesExA` callback (`lfCharSet == 0x80` -> `0x86`) and default `"ＭＳ ゴシック"` vector search (`jz found` -> `jmp found`) alongside setting `lfFaceName = "Microsoft YaHei"` in `Hook_EnumFontFamiliesExA`, preventing empty `std::vector<LOGFONTA>` `_invalid_parameter_noinfo` (`0xc0000417`) crashes on CP936 Windows.
  - Documented hooking `GetACP`/`GetOEMCP` -> `932`, `GetLocaleInfoA` -> `0x0411`, `render.dll!D3DXCreateFontA`, and `MENUEX_TEMPLATE` (`ver=1`) + `DIALOGEX`/`DIALOG` via `FindResourceA`/`LoadResource`/`SizeofResource` (noting `imm32` `0x81` comparison for resource IDs `>= 128`).
- **Stripped-Ruby `.a0` `0xfe` Terminator Rule** ([`references/engine_and_patching.md`](./references/engine_and_patching.md)):
  - Clarified checking `b"\xff\xff" not in new_raw` (rebuilt chunk) so `.a0` `S` chunks whose original `\xff\xff` ruby tags were stripped by `VNTextPatch` always receive a trailing `0xfe`.

---

## [1.2.2] - 2026-11-22

### Added
- **CSystem Append Archive Extractor & Repacker** ([`scripts/csystem_append.py`](./scripts/csystem_append.py)):
  - Added `extract` and `pack` CLI subcommands powered by `CSystemArc.ArchiveReader` / `ArchiveWriter.WriteIndex()` via .NET reflection, extracting `.a0` scripts directly from `append.ini` (`.dat` + `.app`) archives without crashing on `type b0` delta images, and appending rebuilt `.a0` files idempotently back into `.app` / `.dat`.

### Changed & Fixed
- **Unified `sjis_ext.bin` & Complete-Export `winmm.dll` Proxy Hardening** ([`SKILL.md`](./SKILL.md), [`references/engine_and_patching.md`](./references/engine_and_patching.md)):
  - Documented staging both main-game (`Arc04.dat`) and append (`.app`) JSONs in one `VNTextPatch insertlocal` pass so `sjis_ext.bin` covers every CJK glyph across both campaigns.
  - Documented using a complete-export `winmm.dll` proxy (all 192 `SysWOW64\winmm.dll` exports, `codeCursor` aligned past `exports * 8`) when unpacked EXEs drop `VERSION.dll` or trigger AV false positives on `.patch` (`Trojan:Win32/Wacatac.B!ml`), avoiding `D3DXCreateFontIndirect FALSE` and `0xc0000142`.
  - Documented full Win32 `DIALOGEX` & common-control localization hooks (`TextOutA`, `SetDlgItemTextA`, `SendMessageA` for `WM_SETTEXT`/`CB_*`/`LB_*`/`TCM_INSERTITEMA`/`LVM_*`, plus `#32770`-filtered `ShowWindow` + `EnumChildWindows`), noting that omitting the `#32770` class filter causes severe main-window traversal lag whereas `4x` `GetGlyphOutlineW` itself only costs ~`142 ms` / 1,000 glyphs.

---

## [1.2.1] - 2026-11-20

### Added & Changed
- **Smart Batch Coalescing, Compact Payloads & Per-Batch Glossary Filtering** ([`scripts/translate_wave.py`](./scripts/translate_wave.py), [`scripts/api_translate_wave.py`](./scripts/api_translate_wave.py)):
  - Added compact `idx\tspeaker\tmessage` input encoding (eliminating repeated JSON keys/indentation and omitting already-mapped speaker names in output), per-batch glossary/speaker filtering (injecting only terms appearing in the current batch), and 240-line / 16k-char smart coalescing (`coalesce_max_lines=240` in `run_workflow`; `--pack-lines 240 --pack-chars 16000` in API worker) plus automatic primary TM pre-fill and post-wave propagation.
- **Natural SFX & H-Scene Sensual / Organ-Action Fidelity** ([`SKILL.md`](./SKILL.md), [`scripts/translate_wave.py`](./scripts/translate_wave.py), [`scripts/retry_blocked.py`](./scripts/retry_blocked.py)):
  - Refined translation instructions to render Japanese kana SFX into idiomatic Chinese sound textures/cadence and preserve authentic Galgame H-scene tension, anatomical terminology, and visceral organ actions/reactions without medical flattening.
- **Per-Line Refusal Leak Guard** ([`scripts/translate_wave.py`](./scripts/translate_wave.py), [`scripts/retry_blocked.py`](./scripts/retry_blocked.py)):
  - Added `REFUSAL_RE` verification across every returned item so refusal strings (`Unable to fulfill`, `Prohibited Use`, etc.) can never silently overwrite `chunks_out/*.json`.
- **Repository Hygiene** ([`.gitignore`](./.gitignore)):
  - Added `.gitignore` excluding `__pycache__/`, `*.py[cod]`, `*api_keys*`, and `*quota_state*.json`.

---

## [1.2.0] - 2026-11-20

### Added
- **Per-Key & Per-Project AI Studio Quota Manager** ([`scripts/key_quota_manager.py`](./scripts/key_quota_manager.py)):
  - Added persistent `key_quota_state.json` ledger storing only SHA-256 key fingerprints and masked prefixes (never persists raw secret API keys).
  - Enforces automatic daily quota rollover at **00:00 Pacific Time (`America/Los_Angeles`)** with countdown to local reset time.
  - Groups keys sharing a Google Cloud project (`project=<group>`) into a single shared quota pool so multi-key allocations under one project do not double-count free-tier limits.
  - Pre-flight 60s rolling **RPM** / **TPM** (accounting for `thinkingLevel=HIGH` thinking tokens) sliding-window pacing and least-used / weight-aware fair RPD allocation (`--reserve-rpd`, `--cap`, `--state-file` cross-project sharing).
  - Parses `429 RESOURCE_EXHAUSTED` JSON `QuotaFailure` (`PerDay` vs `PerMinute`) and `RetryInfo.retryDelay`, tracks `usageMetadata` (`promptTokenCount`, `candidatesTokenCount`, `thoughtsTokenCount`), and isolates invalid `400/403` keys cleanly.
  - Added CLI subcommands: `status`, `set-limit`, `plan`, `check-models` (zero `generateContent` RPD cost via `GET /v1beta/models`), and `reset`, plus `--plan-only` in `api_translate_wave.py`.

### Changed & Fixed
- **Save/Load Screen Mojibake Fix** ([`SKILL.md`](./SKILL.md), [`references/engine_and_patching.md`](./references/engine_and_patching.md)):
  - Documented the root cause when `VNTextProxy` (`msacm32.dll`) or dialogue-only hooks leave `USER32.dll!DrawTextA`, `USER32.dll!DrawTextExA`, and `GDI32.dll!ExtTextOutA` unhooked: Save/Load titles, timestamps, and `sjis_ext.bin` previews render as CP936 mojibake on Simplified Chinese Windows.
  - Added standard fix recipe: expand `.patch` section (`SizeOfRawData`, `SizeOfImage`, `CheckSum`), load `sjis_ext.bin` in `EntryStub` (skipping invalid trail bytes `0x09, 0x0A, 0x0D, 0x20, 0x2C`), and hook IAT `DrawTextA`/`DrawTextExA`/`ExtTextOutA` -> `sjis_ext.bin` + CP932 -> `*W`.
- **Bonus / Variant EXE & Third-Party Patch Safety**:
  - Added mandatory per-executable REA VA verification for bonus/fandisc EXEs (even when sharing identical engine DLLs like `render.dll` / `msacm32.dll`) and explicit guard against merging partial third-party `winmm.dll` proxy patches onto standalone portable builds.
- **Script & Ruby Audit Enhancements** ([`scripts/audit_scripts.py`](./scripts/audit_scripts.py)):
  - Added `argparse` support (`--dir`/`--project`, `--orig-dir`, `--portable-dir`) with automatic resolution of `work_<variant>` / `*_portable` layouts.
  - Added `[WARN]` detector for literal emphasis-dot / Japanese ruby annotations (`[・・・/...]`) left untranslated inside `gt_output/*.json`.
- **API Workers Integrated with QuotaManager** ([`scripts/api_translate_wave.py`](./scripts/api_translate_wave.py), [`scripts/api_retry_blocked.py`](./scripts/api_retry_blocked.py)):
  - Upgraded from ephemeral process-local cooldowns to persistent `QuotaManager` leases, token accounting, and post-wave quota summaries.

---

## [1.1.0] - 2026-11-16

### Added
- **13-Engine Universal Reference Matrix** ([`references/multi_engine_guide.md`](./references/multi_engine_guide.md)):
  - Added detection fingerprints, extraction, injection, encoding, and font/UI guides for `CSystem`, `Kirikiri 2/Z`, `Artemis`, `SiglusEngine/RealLive`, `BGI/Ethornell`, `CatSystem2`, `WillPlus/AdvHD`, `Qlie`, `YU-RIS`, `Majiro`, `Unity (Naninovel/Utage)`, `Ren'Py`, and `Electron/TyranoScript/RPG Maker`.
- **Recollection TM Deduplication & Blocked Recovery** ([`scripts/sync_recall_tm.py`](./scripts/sync_recall_tm.py)):
  - Added zero-API-cost exact-match translation memory sync for duplicate Recollection/Replay scripts, `--recover-blocked` cross-recovery for previously safety-blocked slices, and `--rechunk-todo 200` to optimize external daily RPD quotas.
- **External Multi-Key AI Studio Workers** ([`scripts/api_translate_wave.py`](./scripts/api_translate_wave.py), [`scripts/api_retry_blocked.py`](./scripts/api_retry_blocked.py)):
  - Added Google AI Studio REST API translation & layered retry workers supporting `thinkingLevel="HIGH"`, strict JSON schema output, multi-key rotation, `IncompleteRead`-safe `429` parsing, and socket retry handling.

### Changed & Fixed
- **Dynamic Win32 `DIALOGEX` Localization**: Documented in-place `.rdata` GBK patching for runtime `SendMessageA(CB_ADDSTRING / WM_SETTEXT)` controls (texture filters, GPU hardware info) while preserving `.patch` caption lookup strings.
- **Gallery/Manual `S` Slot Alignment & Whitespace Preservation**: Added handling for leading centering blank `\x81@\xfe` preservation and trailing empty `b"\xfe"` padding when `len(pat_s) < len(orig_s)`, plus preserving `\u3000` whitespace lines verbatim in translation workers.

---

## [1.0.0] - 2026-11-16

### Added
- Initial release of **`vn-localization`** skill ([`SKILL.md`](./SKILL.md), [`README.md`](./README.md), [`references/engine_and_patching.md`](./references/engine_and_patching.md)):
  - End-to-end CSystem + REA reverse engineering + GalTransl (`gt_input/` / `gt_output/` / categorized `glossary.json`) workflow.
  - Standalone registry-free & Locale-Emulator-free portable EXE patching (`.patch` section, `HKLM -> HKCU` redirect, `4x` supersampled `GetGlyphOutlineA` + `0.80` gamma LUT + `900 -> 400` outline weight clamp + Porter-Duff Over alpha compositing).
  - Adaptive `run_workflow` translation & layered safety-slice isolation (`translate_wave.py`, `retry_blocked.py`, `check_progress.py`).
  - Anti-loop `1:1` `M`-aligned `.a0` script reconstruction & unpacked binary verification (`audit_scripts.py`).
