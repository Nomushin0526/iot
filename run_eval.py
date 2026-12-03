#!/usr/bin/env python3
"""評価用の音声をまとめて判定する (Thonny で開いて「実行」するだけ。引数なし)。

1. data/eval_audio/ にある音声ファイルを探す
     ファイル名が scam で始まる → 詐欺 (正解 1)
     ファイル名が normal で始まる → 正常 (正解 0)
     例: scam_docomo.m4a, scam_police1.mp3, normal_clinic.m4a
2. 一覧表 data/eval_set.csv を自動で作る (前に手で書いた番号などは残す)
3. 文字起こしをする (2回目からは保存した結果を使うので速い)
4. 学習モデルとキーワード判定で評価し、比較表を出す

Gemma (Ollama) でも比べたいときは、ターミナルで:
    cd ~/iot && ~/iot-venv/bin/python run_eval.py --with-ollama
run_server.py は止めてから実行すること (文字起こしでCPUとメモリを使うため)。
"""
import csv
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))

from checker import config  # noqa: E402
from checker.evaluate import eval_csv  # noqa: E402

AUDIO_DIR = ROOT / "data" / "eval_audio"
CSV_PATH = ROOT / "data" / "eval_set.csv"
EXTS = {".m4a", ".mp3", ".wav", ".aac", ".ogg", ".flac", ".mp4"}
FIELDS = ["audio", "text", "number", "label", "category"]


def build_csv() -> int:
    if not AUDIO_DIR.exists():
        AUDIO_DIR.mkdir(parents=True)
        raise SystemExit(f"{AUDIO_DIR} を作りました。ここに音声ファイルを入れてから、もう一度実行してください。")

    old = {}
    if CSV_PATH.exists():
        for row in csv.DictReader(CSV_PATH.open(encoding="utf-8")):
            old[(row.get("audio") or "").strip() or ("text:" + (row.get("text") or ""))] = row

    rows, skipped = [], []
    for f in sorted(AUDIO_DIR.iterdir()):
        if f.suffix.lower() not in EXTS:
            continue
        name = f.stem.lower()
        if name.startswith("scam"):
            label = "1"
        elif name.startswith("normal"):
            label = "0"
        else:
            skipped.append(f.name)
            continue
        key = f"eval_audio/{f.name}"
        prev = old.pop(key, {})
        rows.append({"audio": key, "text": "", "number": prev.get("number", ""),
                     "label": label, "category": prev.get("category") or f.stem})
    # 手で書いた「文字だけ」の行は残す
    rows += [{k: r.get(k, "") for k in FIELDS} for k, r in old.items() if k.startswith("text:")]

    if skipped:
        print("名前が scam / normal で始まらないので使わないファイル:", ", ".join(skipped))
    if not rows:
        raise SystemExit(f"{AUDIO_DIR} に scam_〜 / normal_〜 という名前の音声がありません。")
    with CSV_PATH.open("w", newline="", encoding="utf-8") as fp:
        w = csv.DictWriter(fp, fieldnames=FIELDS)
        w.writeheader()
        w.writerows(rows)
    n_scam = sum(r["label"] == "1" for r in rows)
    print(f"一覧表を作りました: {CSV_PATH}  (詐欺 {n_scam} 件 / 正常 {len(rows) - n_scam} 件)")
    return len(rows)


def main():
    build_csv()
    backends = "classifier,keyword,ollama" if "--with-ollama" in sys.argv else "classifier,keyword"
    eval_csv(CSV_PATH, config.NOTIFY_THRESHOLD, backends)


if __name__ == "__main__":
    main()
