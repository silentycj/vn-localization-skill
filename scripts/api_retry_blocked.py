"""Layered slice-down retry for refused chunks via Google AI Studio API.

Reuses translate_lines/init_keys/load_glossary from api_translate_wave.py.
Persists every completed slice incrementally to chunks_out/ and safety_blocked_segments.*
(zero data loss on interrupt) and halts early on consecutive quota_429 failures.

Usage:
    python api_retry_blocked.py [--project <gt_project>] [--keys-file <api_keys.txt>] \
        --mode skipped --chunks chunk_0199.json --sub-size 20 --concurrency 3
    python api_retry_blocked.py --mode blocked --sub-size 10 --concurrency 3
"""

import argparse
import concurrent.futures
import json
import os
import threading
import time
from pathlib import Path

import api_translate_wave as apiw
import key_quota_manager as kqm


def _atomic_write_text(path: Path, text: str) -> None:
    tmp = path.with_suffix(path.suffix + f".tmp.{os.getpid()}")
    tmp.write_text(text, encoding="utf-8")
    for attempt in range(5):
        try:
            os.replace(tmp, path)
            return
        except PermissionError:
            if attempt < 4:
                time.sleep(0.05 * (attempt + 1))
            else:
                path.write_text(text, encoding="utf-8")
                try:
                    tmp.unlink()
                except OSError:
                    pass


def _write_blocked_files(blocked_json: Path, blocked_txt: Path, remaining_blocked: list[dict]) -> None:
    ordered = sorted(remaining_blocked, key=lambda x: (x["chunk"], x["chunk_local_range"][0]))
    _atomic_write_text(blocked_json, json.dumps(ordered, ensure_ascii=False, indent=2))
    lines = [
        "以下段落因触发内容安全拦截、拒翻或配额未完成而保留原句：\n",
        "=" * 72 + "\n",
    ]
    for b in ordered:
        ls, le = b["chunk_local_range"]
        fs, fe = b["file_entry_range"]
        lines.append(
            f"[{b['source_file']}] {b['chunk']} 局部[{ls}:{le}] 文件行号[{fs}:{fe}] "
            f"({b['line_count']}行) | 原因: {b['reason']}\n"
            f"  首句: {b['sample_first']}\n"
            f"  末句: {b['sample_last']}\n\n"
        )
    _atomic_write_text(blocked_txt, "".join(lines))


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--project", help="Path to gt_project or game root")
    parser.add_argument("--keys-file", help="Path to file containing one API key per line")
    parser.add_argument("--state-file", help="Optional path to shared key_quota_state.json")
    parser.add_argument("--reserve-rpd", type=int, help="Keep N daily requests unused per key")
    parser.add_argument("--mode", choices=["skipped", "blocked"], default="skipped")
    parser.add_argument("--model", default="gemini-4-hydrogen")
    parser.add_argument("--thinking-level", default="HIGH")
    parser.add_argument("--sub-size", type=int, default=20)
    parser.add_argument("--concurrency", type=int, default=3)
    parser.add_argument(
        "--max-consec-429",
        type=int,
        default=4,
        help="Stop early after N consecutive quota_429 slice failures (0 disables; default 4)",
    )
    parser.add_argument("--chunks", nargs="*")
    args = parser.parse_args()

    gp = apiw.resolve_gt_project(args.project)
    apiw.init_keys(gp, args.keys_file, state_file=args.state_file, model=args.model, reserve_rpd=args.reserve_rpd)
    chunks_in = gp / "chunks_in"
    chunks_out = gp / "chunks_out"
    chunks_out.mkdir(parents=True, exist_ok=True)
    manifest_path = gp / "manifest.json"
    blocked_json = gp / "safety_blocked_segments.json"
    blocked_txt = gp / "safety_blocked_segments.txt"

    name_map, glossary = apiw.load_glossary(gp)
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    by_chunk = {m["chunk"]: m for m in manifest}
    all_blocked = json.loads(blocked_json.read_text(encoding="utf-8")) if blocked_json.exists() else []
    target_chunks = set(args.chunks or [])

    loaded_orig: dict[str, list[dict]] = {}
    sub_tasks: list[tuple[str, int, int, str]] = []
    selected_keys: set[tuple[str, tuple[int, int]]] = set()

    if args.mode == "skipped":
        for cname in (args.chunks or []):
            if cname in by_chunk:
                orig = json.loads((chunks_in / cname).read_text(encoding="utf-8"))
                loaded_orig[cname] = orig
                for s in range(0, len(orig), args.sub_size):
                    sub_tasks.append((cname, s, min(len(orig), s + args.sub_size), "pending_retry"))
    else:
        selected_segs = [
            b for b in all_blocked
            if (not target_chunks or b["chunk"] in target_chunks) and b["chunk"] in by_chunk
        ]
        for b in selected_segs:
            cname = b["chunk"]
            if cname not in loaded_orig:
                loaded_orig[cname] = json.loads((chunks_in / cname).read_text(encoding="utf-8"))
            ls, le = b["chunk_local_range"]
            selected_keys.add((cname, (ls, le)))
            orig_reason = str(b.get("reason", "pending_retry"))
            for s in range(ls, le, args.sub_size):
                sub_tasks.append((cname, s, min(le, s + args.sub_size), orig_reason))

    if not sub_tasks:
        print("No retry slices to run.")
        return

    # Pre-load chunk buffers and seed blocked_map so unattempted slices are never lost on halt/interrupt.
    merged_by_chunk: dict[str, list[dict]] = {}
    for cname, orig in loaded_orig.items():
        out_path = chunks_out / cname
        merged_by_chunk[cname] = json.loads(out_path.read_text(encoding="utf-8")) if out_path.exists() else list(orig)

    blocked_map: dict[tuple[str, int, int], dict] = {}
    if args.mode == "skipped":
        processed = set(loaded_orig.keys())
        for b in all_blocked:
            if b.get("chunk") not in processed:
                ls, le = b["chunk_local_range"]
                blocked_map[(b["chunk"], ls, le)] = b
    else:
        for b in all_blocked:
            ls, le = b["chunk_local_range"]
            if (b["chunk"], (ls, le)) not in selected_keys:
                blocked_map[(b["chunk"], ls, le)] = b

    for cname, s, e, seed_reason in sub_tasks:
        meta = by_chunk[cname]
        orig = loaded_orig[cname]
        file_base = int(meta["start"])
        blocked_map[(cname, s, e)] = {
            "chunk": cname,
            "source_file": meta["source_file"],
            "chunk_local_range": [s, e],
            "file_entry_range": [file_base + s, file_base + e],
            "line_count": e - s,
            "reason": seed_reason,
            "sample_first": orig[s]["message"],
            "sample_last": orig[e - 1]["message"],
        }

    print(
        f"API retry mode={args.mode}: {len(loaded_orig)} chunks, {len(sub_tasks)} slices "
        f"(sub_size={args.sub_size}, model={args.model}/{args.thinking_level}, "
        f"conc={args.concurrency}, max_consec_429={args.max_consec_429})",
        flush=True,
    )

    io_lock = threading.Lock()
    stop_event = threading.Event()
    stats = {
        "recovered": 0,
        "still_blocked": 0,
        "halted_unattempted": 0,
        "consec_429": 0,
        "chunks_touched": set(),
    }

    def run_slice(task: tuple[str, int, int, str]) -> dict:
        cname, s, e, _ = task
        if stop_event.is_set():
            return {"chunk": cname, "s": s, "e": e, "halted": True}
        src_file = by_chunk[cname]["source_file"]
        sl = loaded_orig[cname][s:e]
        try:
            entries = apiw.translate_lines(
                args.model, f"{cname}[{s}:{e}]", src_file, sl, name_map, glossary, thinking_level=args.thinking_level
            )
            return {"chunk": cname, "s": s, "e": e, "ok": True, "entries": entries}
        except Exception as exc:
            err = str(exc)
            return {"chunk": cname, "s": s, "e": e, "ok": False, "is_429": "quota_429" in err, "reason": err[:300]}

    with concurrent.futures.ThreadPoolExecutor(max_workers=args.concurrency) as pool:
        futures = [pool.submit(run_slice, t) for t in sub_tasks]
        for fut in concurrent.futures.as_completed(futures):
            r = fut.result()
            cname, s, e = r["chunk"], r["s"], r["e"]
            with io_lock:
                if r.get("halted"):
                    stats["halted_unattempted"] += (e - s)
                    continue

                out_path = chunks_out / cname
                merged = merged_by_chunk[cname]
                if r.get("ok"):
                    for off, ent in enumerate(r["entries"]):
                        merged[s + off] = ent
                    _atomic_write_text(out_path, json.dumps(merged, ensure_ascii=False, indent=2))
                    blocked_map.pop((cname, s, e), None)
                    stats["recovered"] += (e - s)
                    stats["consec_429"] = 0
                    stats["chunks_touched"].add(cname)
                    print(f"  [OK]   {cname}[{s}:{e}]: {e - s} lines (saved)", flush=True)
                else:
                    if not out_path.exists():
                        _atomic_write_text(out_path, json.dumps(merged, ensure_ascii=False, indent=2))
                        stats["chunks_touched"].add(cname)
                    if (cname, s, e) in blocked_map:
                        blocked_map[(cname, s, e)]["reason"] = r["reason"]
                    stats["still_blocked"] += (e - s)
                    is_429 = bool(r.get("is_429"))
                    tag = "[429]" if is_429 else "[BLK]"
                    print(f"  {tag:6s} {cname}[{s}:{e}]: {r['reason']}", flush=True)
                    if is_429:
                        stats["consec_429"] += 1
                    else:
                        stats["consec_429"] = 0

                _write_blocked_files(blocked_json, blocked_txt, list(blocked_map.values()))

                if args.max_consec_429 > 0 and stats["consec_429"] >= args.max_consec_429 and not stop_event.is_set():
                    stop_event.set()
                    print(
                        f"  [HALT] Stopping early after {stats['consec_429']} consecutive quota_429 failures "
                        "(all completed slices already saved; remaining slices preserved in safety_blocked_segments.json).",
                        flush=True,
                    )

    # Ensure every touched/seeded chunk exists if mode=skipped wrote partial progress, and finalize blocked files.
    _write_blocked_files(blocked_json, blocked_txt, list(blocked_map.values()))

    print(
        f"\nAPI retry done: chunks_updated={len(stats['chunks_touched'])}, "
        f"recovered={stats['recovered']}, still_blocked={stats['still_blocked']}, "
        f"halted_unattempted={stats['halted_unattempted']}, total_blocked_segs={len(blocked_map)}",
        flush=True,
    )
    print(kqm.format_status_report(apiw.get_quota_manager(), args.model), flush=True)


if __name__ == "__main__":
    main()
