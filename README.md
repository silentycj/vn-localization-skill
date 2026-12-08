# vn-localization

一套面向 **Antigravity Agent** 的视觉小说 / Galgame 端到端汉化与本地化工作流技能（Skill），覆盖从**引擎识别、脚本提取、GalTransl 工程化、独立便携化 EXE 改造（去注册表 / 去 LE）、中文字体高质量渲染**到**实时用量自适应分批翻译、防死循环脚本核对与重打包发布**的完整闭环。

## 核心特性

1. **引擎识别与 REA 逆向定位**
   - 结合 `reverse-engineer-anything`（REA）MCP 与封包指纹（如 CSystem `Arc00~06.dat` + `config.dat` + `render.dll`）定位 Archive 版本、安装检测、区域编码检查与字体渲染调用链。
2. **独立便携化 EXE 改造（免注册表 / 免 Locale Emulator）**
   - 将补丁代码直接固化至新增 `.patch` 节区（清除 `DYNAMIC_BASE`、校验原字节、重算 PE CheckSum），不依赖外置注入器或临时代理 DLL。
   - 绕过安装校验与重定向 `HKLM` 注册表读取，Hook `GetUserDefaultUILanguage` / `GetCPInfo`（配合 `sjis_ext.bin`）及 `*A -> *W` 界面 API；并排查 Unicode `DIALOGEX` 中由 `SendMessageA(CB_ADDSTRING / WM_SETTEXT)` 动态填入的 `.rdata` CP932 字串（如「全屏时纹理过滤设置」下拉框与「显卡设备信息」框），在不破坏 `.patch` 匹配表的前提下原地替换为简中 GBK，无需管理员权限或 LE 即可无乱码运行。
3. **高清简体中文字体渲染优化**
   - 统一替换为 `Microsoft YaHei`（`GB2312_CHARSET`），归一化负 Em 字高并将 `FW_HEAVY (900)` 描边字重钳制为 `400`。
   - 对 `GetGlyphOutlineA` 实施 **`4x` 超采样光栅化 + `0.80` Gamma LUT** 修复小中号密集笔画（如「算」「管」）的 Hinting 粗细跳变，并注入 **Porter-Duff Over 平滑 Alpha 混合** 消除硬边缘与灰边。
4. **GalTransl 兼容结构与固定译名规范**
   - 使用 `CSystemArc.exe` 与 `VNTextPatch.exe` 提取为标准 `gt_input/` / `gt_output/` 结构，切分 `chunks_in/`（100 行/块）+ `manifest.json`。
   - 通过 `glossary.json` 强制维护 `name_map` 与四类固定词表：**【人物名称/称呼】**、**【道具/物品】**、**【地点/机构】**、**【其他专有名词/术法/种族】**。
5. **自适应分批翻译、回想同步与分层拒翻回收（`run_workflow` / TM 交叉找回）**
   - **固定高水准模型**：默认强制使用 `model="inherit"` 并遵循 `humanizer-zh` 润色规则，消除机翻腔与多余译制结构，并完整保留 `\u3000` 等纯空白格式行。
   - **直连 API Key 优先与 12 类全场景智能熔断**：若用户提供了外部 `--keys-file`，优先使用直连 API 脚本（`api_translate_wave.py` / `api_retry_blocked.py`）以节省 Agent 上下文 Token；若不可用则询问后再切回 IDE 额度。内置 12 类 API 异常识别与熔断机制：自动隔离 `400/401/403`（含泄露 Key、地区/年龄限制、`SERVICE_DISABLED`）坏 Key，`404`（模型不存在）与 `400`（不支持出口 IP）首单全局止损，区分 `PerDay`/`3x idle 429` 与瞬时 `RPM/TPM 429`，并在跨 `>=3` 个池连续 `503`/超时时通过零配额控制面 `GET /v1beta/models` 探针精准判定 **`DAILY_RESET_SURGE_OVERLOAD`（`00:00–02:00 PT` 重置高峰过载）**、**`UPSTREAM_503_QUEUE_OVERLOAD`** 或 **`NETWORK_OR_ENDPOINT_UNREACHABLE`**，立即全局停机汇报、杜绝盲目重试暗扣真实 RPD，同时对 `MAX_TOKENS` 截断自动降档 `LOW` 自愈且严防瞬时 `503` 误标 `hard_blocked`。
   - **回想副本免 API 同步、拒翻清理与 Google 翻译兜底（`sync_recall_tm.py`）**：优先翻译正篇剧本后，用精确译文记忆自动回填回想副本（大幅削减重复请求，保证回想模式同步汉化）；整块拒翻先写入 `skipped_chunks.json`，经 `sub_size=20 -> 10 -> 5` 逐层剥离并结合 `--recover-blocked` 交叉找回；对最终仍拦截的极少数片段，可在用户确认后使用 Google 翻译兜底（保留 `\r\n` 与 `name_map`）实现 `100%` 全清零。
   - **技能同步规范**：每次更新技能并推送 GitHub 时，须同步更新 `SKILL.md`、`CHANGELOG.md` 与 `README.md`。
   - **强制进度汇报**：每次翻译或重试批次结束后自动输出分块、文件覆盖、行数百分比与拦截统计。
6. **原脚本 1:1 防死循环重打包与自动核对（`audit_scripts.py`）**
   - 解决 `VNTextPatch insertlocal` 默认折行拆分 `S` 记录、剥离 `0xfe` 结束符及误改未翻译脚本导致的跳转索引偏移（如 `# N(100)` / `# N(1)` -> `<4c> N(0)` 向后退跳转形成死循环），并兼容特典/说明脚本中前导空格 `\x81@\xfe` 与自动折行合并导致的 `S` 块数缩减（保留前导空行占位与尾部补空 `b"\xfe"`）。
   - 重打包时按原版 `M` 指令流保持 **1:1 chunk 索引与 `0xfe` 规则**，并通过 `audit_scripts.py` 自动解包 `Arc01.dat` / `Arc04.dat` 核对全部分卷脚本与 JSON 质量；打包后须实机启动验证菜单栏、设置对话框控件（`Tab` / `ComboBox` / `Edit`）、故事与回想模式入口以及 Windows 事件日志无 `0xc0000409`/`0xe06d7363` 异常。

## 目录结构

```text
vn-localization/
├── SKILL.md                         # 技能主入口、核心不变量与 6 步工作流说明
├── README.md                        # 仓库说明文档与版本概要
├── CHANGELOG.md                     # 版本迭代记录（v1.0.0 -> v1.2.11）
├── references/
│   ├── multi_engine_guide.md        # 13 类主流 Galgame 引擎解包/注入/字体/UI 通用对照表
│   └── engine_and_patching.md       # 工具参数、GalTransl 词表规范、PE/字体/存档/对话框 Hook 与防死循环打包细节
└── scripts/
    ├── csystem_append.py            # CSystem 追加篇 (.dat + .app) 脚本提取与幂等回封工具
    ├── translate_wave.py            # 实时用量自适应波次并行翻译脚本 (run_workflow)
    ├── retry_blocked.py             # 拒翻分块分层切片重试与安全隔离脚本 (run_workflow)
    ├── key_quota_manager.py         # AI Studio 单 Key/项目额度分配、60s 滑窗限流与 PT 零点重置管理器
    ├── api_translate_wave.py        # Google AI Studio 多 Key 配额调度翻译脚本（支持 PerDay/RPM 区分与 HIGH 思考）
    ├── api_retry_blocked.py         # 配合 AI Studio REST API 与配额管理器的分层切片重试脚本
    ├── sync_recall_tm.py            # 回想副本精确译文记忆同步与拒翻片段交叉找回工具
    ├── check_progress.py            # 翻译进度统计脚本（分块/文件/行数/拦截统计）
    └── audit_scripts.py             # GalTransl JSON 与解包 .a0 二进制脚本 1:1 自动化核对工具
```

## 版本迭代概要（详见 [CHANGELOG.md](./CHANGELOG.md)）

- **v1.2.11 (2026-12-08)**：构建 **12 类外部 API 异常智能诊断与全局快速熔断体系**——`key_quota_manager.py` 新增太平洋零点重置高峰窗口识别（`00:00–02:00 PT`，冬令时北京时间 `16:00–18:00`）、零配额控制面探针（`GET /v1beta/models`）与 `probe [--ping]` 子命令、`record_overload` 跨池 `503`/超时自动判定 `DAILY_RESET_SURGE_OVERLOAD` / `UPSTREAM_503_QUEUE_OVERLOAD` / `NETWORK_OR_ENDPOINT_UNREACHABLE` 立即停机汇报（防止无效重试暗扣上游 RPD），以及 `HTTP 404 MODEL_NOT_FOUND` / `HTTP 400 UNSUPPORTED_REGION_IP` 首单全局致命熔断；`api_translate_wave.py` 新增按思考档位与重置高峰自适应短超时（`--timeout`）、`--max-overload`、`RECITATION` 安全捕获与 `MAX_TOKENS` 截断自动降档 `LOW` 自愈；修复 `api_retry_blocked.py` 将瞬时 `503`/断连单句误标为 `hard_blocked` 的缺陷，并同步更新 `SKILL.md` 规范。
- **v1.2.10 (2026-12-07)**：修复 `api_translate_wave.py` 与 `key_quota_manager.py` 漏拦 `HTTP 401`（`UNAUTHENTICATED`/`ACCESS_TOKEN_TYPE_UNSUPPORTED`）导致坏 Key 反复抢占并污染整波任务的缺陷；新增 `3x idle 429`（60s 零请求时连续 3 次 429 自动升级为 `daily_exhausted`）解决新版接口省略 `PerDay` 导致的 22 秒死等循环；`api_translate_wave.py` 改用 `as_completed` 实时流式打印、增量保存 `skipped_chunks.json` 并补齐 `--max-consec-429`（默认 `6`）熔断；`key_quota_manager.py` 支持逗号多选 `--key 10,11` 精准重置/配置；并在 `SKILL.md` 沉淀 `401 / 403（欧区 GDPR、年龄验证、Workspace）/ 同项目新 Key 秒 429` 排障指南。
- **v1.2.9 (2026-12-06)**：重构抗拒翻重试流水线与工程细节——升级 `sync_recall_tm.py` 新增 `--include-skipped`、`--partial-fill`（零成本部分回填缺失回忆块并仅登记未命中行）及中日同形纯汉字自动放行；升级 `api_retry_blocked.py` 新增 `--dedup` 全局 `(speaker, message)` 去重扇出回填、`--strategy binary` `O(log N)` 二分毒丸定位、`hard_blocked` 永久归档标记与显式授权 `--google-fallback` 谷歌翻译兜底；修复 `audit_scripts.py` 对已汉化着重号（如 `[・・/灌肠]`）的误报；新增简体中文 Windows 下非 GBK 日文目录名（如含 `・` U+30FB 触发 `初期起動エラー 1 / err 00`）的 `SetCurrentDirectoryW` + `GetCurrentDirectoryA/GetModuleFileNameA` `?` 兜底方案、未加密 EXE 的 OEP 前置 `LangID` 根治与 `.patch` BSS 尾部紧凑布局、`run_workflow` `parallel()` 异常隔离及多作共享 `--state-file` 规范。
- **v1.2.8 (2026-12-06)**：重构 `api_retry_blocked.py`，实现**每完成一个切片立刻原子写盘**（同步更新 `chunks_out/` 与 `safety_blocked_segments.*`，中途强杀或断网零丢失、`check_progress.py` 实时可见），并新增 `--max-consec-429`（默认 `4`）连续 429 快速熔断开关，杜绝单个耗尽 Key 拖死整批收尾且完整保留未跑切片。
- **v1.2.7 (2026-12-05)**：新增长时间后台翻译的 **10 分钟定时进度心跳汇报规则**（通过 `schedule(DurationSeconds=600, TimerCondition=<task_id>)` 实现：任务提前结束自动取消，每 10 分钟即使无新进展也主动跑 `check_progress.py` 与配额状态汇报，连续卡死则触发 429 空转熔断）。
- **v1.2.6 (2026-12-05)**：沉淀 AlphaROM 磁盘加密 EXE 的运行期 `version.dll` 代理方案（RWX `.data`、`FF 25` 序言兼容、`EnumFontFamiliesExA` 首次调用打内存补丁、`ReadProcessMemory` 离线转储、中文路径禁全局 `kernel32` 代码页 Hook 与 `UiLocalizerThread`）；揭露并根治 TinkerBell/CSystem 四字段 `LangID` 反非日区低字节 `+13/+17` 乱码暗桩（直改读取点规避构造时序）；补充手写 x86 Hook 零崩溃清单（`iat_MultiByteToWideChar`、`>=0x80` 用 `disp32`、禁用手算短跳、`3B/39` 比较方向与 `TCM_INSERTITEMA` 栈偏移）；新增 `CSystemArc.exe` 禁接 PowerShell `Select-Object -First` 管道防截断、部分进度安全打包与外部 API 持续 429 空转熔断规范。
- **v1.2.5 (2026-12-01)**：修复 Windows 多线程写 `key_quota_state.json` 偶发 `WinError 5` 拒绝访问问题；扩展 `audit_scripts.py` 对 `work/<title>/gt_project` 目录结构的完整 `.a0` 二进制审计支持；补充按长度/限流压力动态调节 `thinkingLevel`（`HIGH/MEDIUM/LOW`）与并发数、正篇优先拆分+回想记忆库双向找回，以及 Windows GUI 实机验证 `BypassSandbox` 规避 `Illegal System DLL Relocation` 的说明。
- **v1.2.2 (2026-11-22)**：新增 CSystem 追加篇（`append.ini` / `.dat` + `.app`）提取与幂等回封脚本 `csystem_append.py`；补充主篇与追加篇统一 `sjis_ext.bin` 生成规范、192 导出全量 `winmm.dll` 代理（规避 `D3DXCreateFontIndirect FALSE` 与 `0xc0000142`）以及 `TextOutA`/`SetDlgItemTextA`/`SendMessageA` + `#32770` `ShowWindow` 对话框全控件汉化方案。
- **v1.2.1 (2026-11-20)**：新增 240 行智能合批、紧凑 `idx\tspeaker\tmessage` 载荷与按批词表过滤、自然拟声词与官能描写保真规范，以及逐行 `REFUSAL_RE` 防拒翻覆盖保护。
- **v1.2.0 (2026-11-20)**：新增 AI Studio 逐 Key / 按 Project 共享池额度管理器 `key_quota_manager.py`（`00:00 PT` 自动清零、60s RPM/TPM 滑窗、`--reserve`/`--cap`、零损耗 `check-models` 与分块预分配 `plan`）；补充 Save/Load 存档屏 `DrawTextA`/`DrawTextExA`/`ExtTextOutA` + `sjis_ext.bin` 解码防乱码方案、特典衍生版 EXE VA 复核与第三方补丁冲突规范；升级 `audit_scripts.py` 对 `work_*` 变体与 `[・・・/...]` 着重号注音残留的检测。
- **v1.1.0 (2026-11-16)**：扩展至 13 类主流 VN 引擎通用指南（`multi_engine_guide.md`），新增回想副本免 API 同步/交叉找回（`sync_recall_tm.py`）与 AI Studio 多 Key REST 翻译/切片工具，完善 Win32 `DIALOGEX` 动态控件 GBK 修复与 `\u3000` 空行保留。
- **v1.0.0 (2026-11-16)**：初始发布完整 CSystem + REA + 独立去注册表/去 LE 便携版 + 4x 超采样字体渲染 + `run_workflow` 分层拒翻剥离 + `1:1` 防死循环核对闭环。

## 快速使用

在您的项目目录中将该仓库放置到 `.agents/skills/vn-localization/`（或全局 Agent 技能目录）下即可被 Antigravity 自动识别与调用：

```powershell
# 查看当前翻译进度
python ".agents/skills/vn-localization/scripts/check_progress.py" "<game_root>/work/gt_project"

# 可选：使用外置 AI Studio 多 Key 轮询翻译（Key 保存在本地文件或 GEMINI_API_KEYS 环境变量中，切勿提交到仓库）
python -u ".agents/skills/vn-localization/scripts/api_translate_wave.py" --project "<game_root>/work/gt_project" --keys-file "<path/to/api_keys.txt>"

# 翻译并重打包后，自动核对 JSON 与解包 .dat 脚本完整性
python ".agents/skills/vn-localization/scripts/audit_scripts.py" "<game_root>"
```
