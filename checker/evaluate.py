"""判定の評価: 正解率・検出率・誤検知率・混同行列。

使い方 (リポジトリ直下で):
  # 1) 実運用ログ: data/check_log.csv の label 列に 1(詐欺)/0(正常) を記入してから
  python -m checker.evaluate --log data/check_log.csv

  # 2) 評価用セット (CSV 列: audio,text,number,label。audio か text のどちらかがあればよい)
  #    県警公開の詐欺音声や、自分で読み上げた正常な留守電をまとめたもの
  python -m checker.evaluate --csv data/eval_set.csv

  # 3) テキストのデータセット (scam_voicemail/data/val.jsonl) で内容判定だけを評価
  python -m checker.evaluate --jsonl scam_voicemail/data/val.jsonl --backend keyword
"""
import argparse
import csv
import json
from collections import Counter, defaultdict
from pathlib import Path

from . import config


def metrics(pairs: list[tuple[int, int]]) -> dict:
    """pairs = [(正解, 予測), ...]  1=詐欺"""
    c = Counter(pairs)
    tp, fn, fp, tn = c[(1, 1)], c[(1, 0)], c[(0, 1)], c[(0, 0)]
    n = len(pairs)
    return {
        "n": n, "tp": tp, "fn": fn, "fp": fp, "tn": tn,
        "accuracy": (tp + tn) / n if n else 0,
        "recall": tp / (tp + fn) if tp + fn else 0,       # 検出率 (詐欺を詐欺と言えた割合)
        "fpr": fp / (fp + tn) if fp + tn else 0,          # 誤検知率 (正常を詐欺と言った割合)
        "precision": tp / (tp + fp) if tp + fp else 0,
    }


def report(title: str, pairs: list[tuple[int, int]], groups: dict[str, list[tuple[int, int]]] | None = None):
    m = metrics(pairs)
    print(f"\n=== {title} (n={m['n']})")
    print(f"正解率 {m['accuracy']:.1%}   検出率 {m['recall']:.1%}   誤検知率 {m['fpr']:.1%}   適合率 {m['precision']:.1%}")
    print("混同行列           予測:詐欺  予測:正常")
    print(f"  正解:詐欺       {m['tp']:>8}  {m['fn']:>8}")
    print(f"  正解:正常       {m['fp']:>8}  {m['tn']:>8}")
    if groups:
        print("カテゴリ別 正解率:")
        for g, ps in sorted(groups.items()):
            print(f"  {g:<26} {metrics(ps)['accuracy']:.1%}  (n={len(ps)})")


def threshold_table(scored: list[tuple[int, int]]):
    """scored = [(正解, 危険度0〜9)]。しきい値ごとの検出率・誤検知率。"""
    print("\nしきい値  検出率  誤検知率   (危険度がしきい値以上を「詐欺」とみなす)")
    for t in range(1, 10):
        m = metrics([(y, int(r >= t)) for y, r in scored])
        mark = "  ← 現在の通知しきい値" if t == config.NOTIFY_THRESHOLD else ""
        print(f"   {t}      {m['recall']:>6.1%}  {m['fpr']:>6.1%}{mark}")


def eval_log(path: Path, threshold: int):
    rows = [r for r in csv.DictReader(path.open(encoding="utf-8")) if r.get("label", "").strip() in ("0", "1")]
    if not rows:
        raise SystemExit(f"{path} に label (1/0) が記入された行がありません")
    scored = [(int(r["label"]), int(r["risk"])) for r in rows]
    report(f"{path.name} 危険度>={threshold}", [(y, int(r >= threshold)) for y, r in scored])
    threshold_table(scored)
    secs = [float(r["transcribe_sec"]) for r in rows if r.get("transcribe_sec")]
    if secs:
        print(f"\n文字起こし時間: 平均 {sum(secs) / len(secs):.1f}秒, 最大 {max(secs):.1f}秒 (n={len(secs)})")


def transcripts_path(csv_path: Path) -> Path:
    return csv_path.with_name(csv_path.stem + ".transcripts.jsonl")


def load_rows_with_text(path: Path, transcribe_missing: bool = True) -> list[dict]:
    """評価セットを読み、音声の行は文字起こし結果を付ける。
    文字起こしは <CSV名>.transcripts.jsonl に保存して再利用する (同じ音声を何度も文字起こししない)。"""
    cache_file = transcripts_path(path)
    cache = {}
    if cache_file.exists():
        for line in cache_file.read_text(encoding="utf-8").splitlines():
            if line.strip():
                c = json.loads(line)
                cache[(c["audio"], c["size"])] = c
    rows = []
    for row in csv.DictReader(path.open(encoding="utf-8")):
        audio = (row.get("audio") or "").strip()
        item = {"audio": audio, "number": row.get("number", ""), "label": int(row["label"]),
                "category": row.get("category") or ("scam" if row["label"].strip() == "1" else "normal"),
                "text": row.get("text") or "", "transcribe_sec": None, "audio_sec": None}
        if audio:
            full = Path(audio) if Path(audio).is_absolute() else path.parent / audio
            if not full.exists():
                raise SystemExit(f"音声ファイルがありません: {full}")
            key = (audio, full.stat().st_size)
            if key not in cache:
                if not transcribe_missing:
                    raise SystemExit(f"文字起こしがまだです: {audio}  (先に --transcribe-only を実行)")
                from .transcribe import transcribe
                tr = transcribe(str(full))
                cache[key] = {"audio": audio, "size": key[1], "text": tr.text, "language": tr.language,
                              "audio_sec": tr.audio_sec, "transcribe_sec": tr.elapsed_sec, "model": tr.model}
                with cache_file.open("a", encoding="utf-8") as f:
                    f.write(json.dumps(cache[key], ensure_ascii=False) + "\n")
                print(f"  [文字起こし] {audio}  {tr.audio_sec}秒の音声 → {tr.elapsed_sec}秒  {tr.text[:40]}")
            c = cache[key]
            item.update(text=c["text"], transcribe_sec=c["transcribe_sec"], audio_sec=c["audio_sec"])
        rows.append(item)
    return rows


def resolve_backends(arg: str | None) -> list[str]:
    from .content_check import ollama_models, pick_backend
    from . import classifier
    if not arg:
        return [pick_backend()]
    if arg == "all":
        names = (["classifier"] if classifier.available() else []) + ["keyword"]
        if ollama_models():
            names.append("ollama")
        return names
    return [b.strip() for b in arg.split(",") if b.strip()]


def eval_csv(path: Path, threshold: int, backend: str | None, transcribe_only: bool = False):
    import time
    from .pipeline import run_check
    rows = load_rows_with_text(path)
    tr_secs = [r["transcribe_sec"] for r in rows if r["transcribe_sec"] is not None]
    if tr_secs:
        print(f"文字起こし: {len(tr_secs)}件  平均 {sum(tr_secs) / len(tr_secs):.1f}秒 / 最大 {max(tr_secs):.1f}秒"
              f"  (保存先: {transcripts_path(path).name})")
    if transcribe_only:
        print("文字起こしだけ完了しました。評価は --backend all を付けて実行してください。")
        return

    backends = resolve_backends(backend)
    summary, out_rows = [], []
    for b in backends:
        print(f"\n----- 内容判定: {b}")
        scored, groups, secs = [], defaultdict(list), []
        for r in rows:
            t = time.time()
            res = run_check(text=r["text"], number=r["number"], source="eval",
                            auto_notify=False, save=False, content_backend=b)
            secs.append(time.time() - t)
            y = r["label"]
            scored.append((y, res["risk"]))
            groups[r["category"]].append((y, int(res["risk"] >= threshold)))
            mark = "OK" if (res["risk"] >= threshold) == bool(y) else "NG"
            print(f"  {mark} label={y} risk={res['risk']} content={res.get('content_score')} "
                  f"{(r['audio'] or r['text'])[:36]}")
            out_rows.append({"backend": b, "audio": r["audio"], "label": y, "category": r["category"],
                             "risk": res["risk"], "content_score": res.get("content_score"),
                             "content_backend": res.get("content_backend"), "judge_sec": round(secs[-1], 2),
                             "transcribe_sec": r["transcribe_sec"], "transcript": r["text"]})
        report(f"{path.name} [{b}] 危険度>={threshold}", [(y, int(k >= threshold)) for y, k in scored], groups)
        threshold_table(scored)
        m = metrics([(y, int(k >= threshold)) for y, k in scored])
        summary.append((b, m, sum(secs) / len(secs)))

    tr_avg = sum(tr_secs) / len(tr_secs) if tr_secs else 0
    print(f"\n===== 比較 (危険度 {threshold} 以上を詐欺とみなす, n={len(rows)}) =====")
    print(f"{'方式':<12}{'正解率':>8}{'検出率':>8}{'誤検知率':>9}{'判定時間/件':>12}{'文字起こし込み':>14}")
    for b, m, sec in summary:
        print(f"{b:<12}{m['accuracy']:>8.1%}{m['recall']:>8.1%}{m['fpr']:>9.1%}{sec:>10.2f}秒{sec + tr_avg:>12.1f}秒")
    out = path.with_name(path.stem + ".results.csv")
    with out.open("w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=list(out_rows[0].keys()))
        w.writeheader()
        w.writerows(out_rows)
    print(f"\n1件ごとの結果: {out}")


def eval_jsonl(path: Path, backend: str, score_threshold: float, limit: int):
    from .content_check import check_content
    rows = [json.loads(l) for l in path.open(encoding="utf-8") if l.strip()]
    if limit:
        rows = rows[:limit]
    pairs, groups = [], defaultdict(list)
    for i, r in enumerate(rows, 1):
        c = check_content(r["text"], backend)
        p = (r["label"], int(c.score >= score_threshold))
        pairs.append(p)
        groups[r["category"]].append(p)
        if backend != "keyword" and i % 20 == 0:
            print(f"  {i}/{len(rows)}")
    report(f"{path.name} 内容スコア>={score_threshold} ({backend})", pairs, groups)


def main():
    ap = argparse.ArgumentParser()
    src = ap.add_mutually_exclusive_group(required=True)
    src.add_argument("--log", type=Path)
    src.add_argument("--csv", type=Path)
    src.add_argument("--jsonl", type=Path)
    ap.add_argument("--threshold", type=int, default=config.NOTIFY_THRESHOLD, help="危険度のしきい値 (0〜9)")
    ap.add_argument("--score-threshold", type=float, default=0.5, help="--jsonl 用: 内容スコアのしきい値")
    ap.add_argument("--backend", default=None,
                    help="classifier / keyword / ollama / anthropic / openai をカンマ区切り、または all (省略時は自動)")
    ap.add_argument("--transcribe-only", action="store_true",
                    help="--csv 用: 文字起こしだけ先に行って保存する (講義前に実行しておくと評価が速い)")
    ap.add_argument("--limit", type=int, default=0)
    args = ap.parse_args()
    if args.log:
        eval_log(args.log, args.threshold)
    elif args.csv:
        eval_csv(args.csv, args.threshold, args.backend, args.transcribe_only)
    else:
        eval_jsonl(args.jsonl, args.backend or "keyword", args.score_threshold, args.limit)


if __name__ == "__main__":
    main()
