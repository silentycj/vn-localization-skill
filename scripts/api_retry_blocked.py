"""Layered slice-down, global-dedup binary-search, and opt-in Google fallback retry for refused scripts.

Reuses translate_lines/init_keys/load_glossary from api_translate_wave.py.
Persists every completed slice/batch incrementally to chunks_out/ and safety_blocked_segments.*
(zero data loss on interrupt) and halts early on consecutive quota_429 failures.

Usage:
    # Classic chunk-slice retry for skipped chunks
    python api_retry_blocked.py --project <gt_project> --keys-file <keys.txt> \
        --mode skipped --chunks chunk_0199.json --sub-size 20 --concurrency 3

    # v1.2.9 Global-dedup + binary-search poison-pill isolation (recommended for blocked segments)
    python api_retry_blocked.py --project <gt_project> --keys-file <keys.txt> \
        --mode blocked --dedup --strategy binary --sub-size 15 --thinking-level LOW --concurrency 3

    # Explicit opt-in Google Translate fallback for final single-line hard_blocked entries
    python api_retry_blocked.py --project <gt_project> --mode blocked --google-fallback
"""

import argparse
import concurrent.futures
import json
import os
import re
import threading
import time
import urllib.parse
import urllib.request
from pathlib import Path

import api_translate_wave as apiw
import key_quota_manager as kqm

RUBY_RE = re.compile(r"\[[^/\]]+/([^\]]+)\]")


def _is_non_content_halt_or_transient(err: str) -> bool:
    low = err.lower()
    return any(
        tok in low
        for tok in (
            "quota_429",
            "upstream_503_overload_halted",
            "fatal_api_halt",
            "http_400_bad_request",
            "http_50",
            "http_529",
            "http_408",
            "http_499",
            "timed out",
            "timeout",
            "remote end closed",
            "incompleteread",
            "connection",
            "reset by peer",
            "ssl",
            "eof occurred",
        )
    )


def _is_global_halt_error(err: str) -> bool:
    return ("upstream_503_overload_halted" in err) or ("fatal_api_halt" in err)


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


def _rebuild_blocked_entries(
    preserved_segs: list[dict],
    unresolved_slots: dict[tuple[str, int], str],
    by_chunk: dict[str, dict],
    loaded_orig: dict[str, list[dict]],
) -> list[dict]:
    """Group remaining (chunk, idx) -> reason slots into contiguous segment records."""
    by_c: dict[str, list[tuple[int, str]]] = {}
    for (cname, idx), reason in unresolved_slots.items():
        by_c.setdefault(cname, []).append((idx, reason))

    out = list(preserved_segs)
    for cname, items in sorted(by_c.items()):
        items.sort(key=lambda x: x[0])
        meta = by_chunk[cname]
        orig = loaded_orig[cname]
        base = int(meta["start"])
        run_s, run_reason = items[0]
        run_prev = run_s
        for idx, reason in items[1:] + [(None, None)]:
            if idx is not None and idx == run_prev + 1 and reason == run_reason:
                run_prev = idx
                continue
            out.append(
                {
                    "chunk": cname,
                    "source_file": meta["source_file"],
                    "chunk_local_range": [run_s, run_prev + 1],
                    "file_entry_range": [base + run_s, base + run_prev + 1],
                    "line_count": run_prev - run_s + 1,
                    "reason": run_reason,
                    "sample_first": orig[run_s]["message"],
                    "sample_last": orig[run_prev]["message"],
                }
            )
            if idx is not None:
                run_s = run_prev = idx
                run_reason = reason
    return out


def _gtranslate_line(text: str) -> str:
    clean = RUBY_RE.sub(r"\1", text)
    has_q = clean.startswith("「") and clean.endswith("」")
    inner = clean[1:-1] if has_q else clean
    url = (
        "https://translate.googleapis.com/translate_a/single"
        "?client=gtx&sl=ja&tl=zh-CN&dt=t&q=" + urllib.parse.quote(inner)
    )
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=20) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    tr = "".join(seg[0] for seg in data[0] if seg and seg[0]).strip()
    if has_q:
        tr = tr.strip("「」“”\"'")
        tr = f"「{tr}」"
    return tr


def _run_google_fallback(
    gp: Path,
    by_chunk: dict[str, dict],
    all_blocked: list[dict],
    target_chunks: set[str],
    name_map: dict[str, str],
) -> None:
    chunks_in = gp / "chunks_in"
    chunks_out = gp / "chunks_out"
    blocked_json = gp / "safety_blocked_segments.json"
    blocked_txt = gp / "safety_blocked_segments.txt"

    loaded_orig: dict[str, list[dict]] = {}
    merged_by_chunk: dict[str, list[dict]] = {}
    preserved_segs: list[dict] = []
    unresolved_slots: dict[tuple[str, int], str] = {}
    uniq_slots: dict[tuple[str, str], list[tuple[str, int]]] = {}

    for b in all_blocked:
        cname = b["chunk"]
        if (target_chunks and cname not in target_chunks) or cname not in by_chunk:
            preserved_segs.append(b)
            continue
        if cname not in loaded_orig:
            orig = json.loads((chunks_in / cname).read_text(encoding="utf-8"))
            loaded_orig[cname] = orig
            out_p = chunks_out / cname
            merged_by_chunk[cname] = json.loads(out_p.read_text(encoding="utf-8")) if out_p.exists() else list(orig)
        ls, le = b["chunk_local_range"]
        reason = str(b.get("reason", "hard_blocked"))
        for idx in range(ls, le):
            sr = loaded_orig[cname][idx]
            unresolved_slots[(cname, idx)] = reason
            uniq_slots.setdefault((sr.get("name", ""), sr["message"]), []).append((cname, idx))

    if not uniq_slots:
        print("No blocked lines to translate with Google Translate fallback.")
        return

    print(
        f"Google Translate fallback (explicit opt-in): {len(uniq_slots)} unique lines "
        f"across {len(unresolved_slots)} slots",
        flush=True,
    )
    touched: set[str] = set()
    ok_uniq = 0
    ok_slots = 0
    for i, (key, slots) in enumerate(uniq_slots.items(), 1):
        nm, msg = key
        try:
            tr = _gtranslate_line(msg)
            if not tr:
                raise RuntimeError("empty response")
            for cname, idx in slots:
                sr = loaded_orig[cname][idx]
                rec = {}
                if "name" in sr:
                    rec["name"] = name_map.get(sr["name"], sr["name"])
                rec["message"] = tr
                merged_by_chunk[cname][idx] = rec
                unresolved_slots.pop((cname, idx), None)
                touched.add(cname)
                ok_slots += 1
            ok_uniq += 1
            print(f"  [GT] [{i}/{len(uniq_slots)}] OK ({len(slots)} slots)", flush=True)
            time.sleep(0.25)
        except Exception as exc:
            print(f"  [ERR] [{i}/{len(uniq_slots)}] {str(exc)[:160]}", flush=True)

    for cname in sorted(touched):
        _atomic_write_text(chunks_out / cname, json.dumps(merged_by_chunk[cname], ensure_ascii=False, indent=2))
    rem = _rebuild_blocked_entries(preserved_segs, unresolved_slots, by_chunk, loaded_orig)
    _write_blocked_files(blocked_json, blocked_txt, rem)
    print(
        f"\nGoogle fallback done: unique_ok={ok_uniq}/{len(uniq_slots)}, "
        f"slots_updated={ok_slots}, remaining_segments={len(rem)}",
        flush=True,
    )


def _run_dedup_blocked(
    args: argparse.Namespace,
    gp: Path,
    by_chunk: dict[str, dict],
    all_blocked: list[dict],
    target_chunks: set[str],
    name_map: dict[str, str],
    glossary: str,
) -> None:
    chunks_in = gp / "chunks_in"
    chunks_out = gp / "chunks_out"
    blocked_json = gp / "safety_blocked_segments.json"
    blocked_txt = gp / "safety_blocked_segments.txt"

    loaded_orig: dict[str, list[dict]] = {}
    merged_by_chunk: dict[str, list[dict]] = {}
    preserved_segs: list[dict] = []
    unresolved_slots: dict[tuple[str, int], str] = {}
    uniq_order: list[tuple[str, str]] = []
    uniq_slots: dict[tuple[str, str], list[tuple[str, int]]] = {}
    skipped_hard = 0

    for b in all_blocked:
        cname = b["chunk"]
        reason = str(b.get("reason", "pending_retry"))
        if (target_chunks and cname not in target_chunks) or cname not in by_chunk:
            preserved_segs.append(b)
            continue
        if reason == "hard_blocked" and not args.include_hard_blocked:
            preserved_segs.append(b)
            skipped_hard += int(b.get("line_count", 0))
            continue
        if cname not in loaded_orig:
            orig = json.loads((chunks_in / cname).read_text(encoding="utf-8"))
            loaded_orig[cname] = orig
            out_p = chunks_out / cname
            merged_by_chunk[cname] = json.loads(out_p.read_text(encoding="utf-8")) if out_p.exists() else list(orig)
        ls, le = b["chunk_local_range"]
        for idx in range(ls, le):
            sr = loaded_orig[cname][idx]
            unresolved_slots[(cname, idx)] = reason
            key = (sr.get("name", ""), sr["message"])
            if key not in uniq_slots:
                uniq_order.append(key)
                uniq_slots[key] = []
            uniq_slots[key].append((cname, idx))

    if not uniq_order:
        print(f"No dedup retry lines to run (skipped_hard_blocked={skipped_hard} lines).")
        return

    batches = [
        (i, uniq_order[i : i + args.sub_size])
        for i in range(0, len(uniq_order), args.sub_size)
    ]
    print(
        f"API dedup retry: {len(uniq_order)} unique lines ({len(unresolved_slots)} slots, "
        f"skipped_hard={skipped_hard}L) in {len(batches)} initial batch(es) "
        f"(sub_size={args.sub_size}, strategy={args.strategy}, model={args.model}/{args.thinking_level}, "
        f"conc={args.concurrency}, max_consec_429={args.max_consec_429})",
        flush=True,
    )

    io_lock = threading.Lock()
    stop_event = threading.Event()
    stats = {
        "uniq_ok": 0,
        "slots_ok": 0,
        "hard_blocked": 0,
        "halted_uniq": 0,
        "consec_429": 0,
        "chunks_touched": set(),
    }

    def persist_recovered(items: list[tuple[str, str]], entries: list[dict], tag: str) -> None:
        with io_lock:
            touched_now: set[str] = set()
            slot_cnt = 0
            for key, ent in zip(items, entries):
                tr_msg = ent["message"]
                for cname, idx in uniq_slots[key]:
                    sr = loaded_orig[cname][idx]
                    rec = {}
                    if "name" in sr:
                        rec["name"] = name_map.get(sr["name"], ent.get("name", sr["name"]))
                    rec["message"] = tr_msg
                    merged_by_chunk[cname][idx] = rec
                    unresolved_slots.pop((cname, idx), None)
                    touched_now.add(cname)
                    stats["chunks_touched"].add(cname)
                    slot_cnt += 1
            for cname in touched_now:
                _atomic_write_text(
                    chunks_out / cname,
                    json.dumps(merged_by_chunk[cname], ensure_ascii=False, indent=2),
                )
            rem = _rebuild_blocked_entries(preserved_segs, unresolved_slots, by_chunk, loaded_orig)
            _write_blocked_files(blocked_json, blocked_txt, rem)
            stats["uniq_ok"] += len(items)
            stats["slots_ok"] += slot_cnt
            stats["consec_429"] = 0
            print(f"  [OK]   {tag}: {len(items)} unique -> {slot_cnt} slots (saved)", flush=True)

    def mark_failure(items: list[tuple[str, str]], reason: str, is_429: bool, is_non_content: bool, tag: str) -> None:
        with io_lock:
            is_global_halt = _is_global_halt_error(reason)
            if not is_non_content and len(items) == 1:
                slot_reason = "hard_blocked"
                stats["hard_blocked"] += 1
            elif is_non_content:
                slot_reason = reason[:180]
            else:
                slot_reason = reason
            for key in items:
                for cname, idx in uniq_slots[key]:
                    if (cname, idx) in unresolved_slots:
                        unresolved_slots[(cname, idx)] = slot_reason
            rem = _rebuild_blocked_entries(preserved_segs, unresolved_slots, by_chunk, loaded_orig)
            _write_blocked_files(blocked_json, blocked_txt, rem)
            label = "[HALT]" if is_global_halt else ("[429]" if is_429 else ("[TRAN]" if is_non_content else ("[HARD]" if slot_reason == "hard_blocked" else "[BLK]")))
            print(f"  {label:6s} {tag} ({len(items)}L): {reason[:220]}", flush=True)
            if is_global_halt and not stop_event.is_set():
                stop_event.set()
                print(
                    f"  [HALT] Global API circuit breaker tripped ({reason[:220]}); "
                    "stopping immediately without marking transient lines as hard_blocked.",
                    flush=True,
                )
            elif is_429:
                stats["consec_429"] += 1
                if args.max_consec_429 > 0 and stats["consec_429"] >= args.max_consec_429 and not stop_event.is_set():
                    stop_event.set()
                    print(
                        f"  [HALT] Stopping early after {stats['consec_429']} consecutive quota_429 failures "
                        "(all completed lines already saved; remaining preserved in safety_blocked_segments.json).",
                        flush=True,
                    )
            else:
                stats["consec_429"] = 0

    def process_slice(items: list[tuple[str, str]], tag: str) -> None:
        if stop_event.is_set():
            with io_lock:
                stats["halted_uniq"] += len(items)
            return
        rows = [({"name": nm, "message": msg} if nm else {"message": msg}) for nm, msg in items]
        try:
            entries = apiw.translate_lines(
                args.model,
                tag,
                "dedup_pool",
                rows,
                name_map,
                glossary,
                thinking_level=args.thinking_level,
                request_timeout=args.timeout,
                max_overload=args.max_overload,
            )
            persist_recovered(items, entries, tag)
            return
        except Exception as exc:
            err = str(exc)[:320]
            is_429 = "quota_429" in err
            is_non_content = _is_non_content_halt_or_transient(err)
            if is_non_content or len(items) <= 1 or args.strategy != "binary":
                mark_failure(items, err, is_429, is_non_content, tag)
                return
            with io_lock:
                stats["consec_429"] = 0
                print(f"  [SPLIT] {tag} ({len(items)}L) refused -> bisecting ({err[:90]})", flush=True)
            mid = len(items) // 2
            process_slice(items[:mid], f"{tag}L")
            process_slice(items[mid:], f"{tag}R")

    with concurrent.futures.ThreadPoolExecutor(max_workers=args.concurrency) as pool:
        futs = [pool.submit(process_slice, items, f"d{off:03d}") for off, items in batches]
        for f in concurrent.futures.as_completed(futs):
            f.result()

    rem = _rebuild_blocked_entries(preserved_segs, unresolved_slots, by_chunk, loaded_orig)
    _write_blocked_files(blocked_json, blocked_txt, rem)
    print(
        f"\nAPI dedup retry done: chunks_updated={len(stats['chunks_touched'])}, "
        f"unique_recovered={stats['uniq_ok']}/{len(uniq_order)}, slots_recovered={stats['slots_ok']}, "
        f"hard_blocked={stats['hard_blocked']}, halted_unattempted={stats['halted_uniq']}, "
        f"total_blocked_segs={len(rem)}",
        flush=True,
    )
    print(kqm.format_status_report(apiw.get_quota_manager(), args.model), flush=True)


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
        "--dedup",
        action="store_true",
        help="Global (name, message) deduplication across blocked segments with fan-out writeback",
    )
    parser.add_argument(
        "--strategy",
        choices=["binary", "fixed"],
        default="binary",
        help="Retry split strategy in --dedup mode: 'binary' bisects refused batches (O(log N)); 'fixed' keeps fixed size",
    )
    parser.add_argument(
        "--include-hard-blocked",
        action="store_true",
        help="Also retry single-line segments previously tagged hard_blocked in --dedup mode",
    )
    parser.add_argument(
        "--google-fallback",
        action="store_true",
        help="Explicit opt-in: translate remaining safety_blocked_segments via Google Translate (requires user consent)",
    )
    parser.add_argument(
        "--max-consec-429",
        type=int,
        default=4,
        help="Stop early after N consecutive quota_429 slice failures (0 disables; default 4)",
    )
    parser.add_argument(
        "--max-overload",
        type=int,
        default=4,
        help="Stop immediately after N consecutive 503/timeout failures across pools (0 disables; default 4)",
    )
    parser.add_argument(
        "--timeout",
        type=int,
        default=0,
        help="Per-request HTTP read timeout in seconds (0 = auto by thinkingLevel & PT reset-surge window)",
    )
    parser.add_argument("--chunks", nargs="*")
    args = parser.parse_args()

    gp = apiw.resolve_gt_project(args.project)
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

    if args.google_fallback:
        _run_google_fallback(gp, by_chunk, all_blocked, target_chunks, name_map)
        return

    apiw.init_keys(gp, args.keys_file, state_file=args.state_file, model=args.model, reserve_rpd=args.reserve_rpd)

    if args.dedup and args.mode == "blocked":
        _run_dedup_blocked(args, gp, by_chunk, all_blocked, target_chunks, name_map, glossary)
        return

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
                args.model,
                f"{cname}[{s}:{e}]",
                src_file,
                sl,
                name_map,
                glossary,
                thinking_level=args.thinking_level,
                request_timeout=args.timeout,
                max_overload=args.max_overload,
            )
            return {"chunk": cname, "s": s, "e": e, "ok": True, "entries": entries}
        except Exception as exc:
            err = str(exc)
            return {
                "chunk": cname,
                "s": s,
                "e": e,
                "ok": False,
                "is_429": "quota_429" in err,
                "is_global_halt": _is_global_halt_error(err),
                "reason": err[:320],
            }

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
                    is_global_halt = bool(r.get("is_global_halt"))
                    if not out_path.exists() and not is_global_halt:
                        _atomic_write_text(out_path, json.dumps(merged, ensure_ascii=False, indent=2))
                        stats["chunks_touched"].add(cname)
                    if (cname, s, e) in blocked_map:
                        blocked_map[(cname, s, e)]["reason"] = r["reason"]
                    stats["still_blocked"] += (e - s)
                    is_429 = bool(r.get("is_429"))
                    tag = "[HALT]" if is_global_halt else ("[429]" if is_429 else "[BLK]")
                    print(f"  {tag:6s} {cname}[{s}:{e}]: {r['reason']}", flush=True)
                    if is_global_halt and not stop_event.is_set():
                        stop_event.set()
                        print(
                            f"  [HALT] Global API circuit breaker tripped: {r['reason']} "
                            "(all completed slices saved; remaining slices preserved in safety_blocked_segments.json).",
                            flush=True,
                        )
                    elif is_429:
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
