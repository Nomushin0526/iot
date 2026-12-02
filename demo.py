#!/usr/bin/env python3
"""発表の実演用: 用意した留守電の音声を、番号を選ぶだけで詐欺チェッカーに送る。

使い方:
  1. Thonny で run_server.py を実行しておく (動かしたままにする)
  2. Thonny は1つのプログラムしか同時に動かせないので、このファイルはターミナルで実行する:
        cd ~/iot && ~/iot-venv/bin/python demo.py
  3. 一覧から番号を選んで Enter → 7セグ・バーグラフ・LED が光り、危険なら Slack に通知される
  4. ブラウザで http://localhost:8000/ を開いておくと、文字起こしと根拠の語句 (赤) が出る

音声は再生しない (教室で音を出さないため)。ファイルを送るだけ。
音声の一覧は data/eval_set.csv (評価用と同じもの) から読む。番号もそこに書いた番号を使う。
"""
import csv
import json
import mimetypes
import sys
import time
import urllib.request
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parent
SERVER = "http://localhost:8000"
LIST_CSV = ROOT / "data" / "eval_set.csv"
LEVEL_JA = {"green": "安全", "yellow": "注意", "red": "危険"}


def load_items() -> list[dict]:
    if not LIST_CSV.exists():
        raise SystemExit(f"{LIST_CSV} がありません (docs/NEXT_STEPS.md の手順3で作る)")
    items = []
    for row in csv.DictReader(LIST_CSV.open(encoding="utf-8")):
        audio = (row.get("audio") or "").strip()
        text = (row.get("text") or "").strip()
        if audio and not (LIST_CSV.parent / audio).exists():
            continue
        if audio or text:
            items.append({"audio": audio, "text": text, "number": row.get("number", ""),
                          "label": row.get("label", ""), "category": row.get("category", "")})
    return items


def post(item: dict) -> dict:
    """multipart/form-data で /check に送る (標準ライブラリのみ)。"""
    boundary = uuid.uuid4().hex
    parts = []

    def field(name, value):
        parts.append(f'--{boundary}\r\nContent-Disposition: form-data; name="{name}"\r\n\r\n{value}\r\n'.encode())

    field("number", item["number"])
    if item["audio"]:
        path = LIST_CSV.parent / item["audio"]
        ctype = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
        parts.append((f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="{path.name}"\r\n'
                      f"Content-Type: {ctype}\r\n\r\n").encode() + path.read_bytes() + b"\r\n")
    else:
        field("text", item["text"])
    parts.append(f"--{boundary}--\r\n".encode())
    req = urllib.request.Request(f"{SERVER}/check", data=b"".join(parts),
                                 headers={"Content-Type": f"multipart/form-data; boundary={boundary}"})
    with urllib.request.urlopen(req, timeout=600) as r:
        return json.load(r)


def main():
    try:
        urllib.request.urlopen(SERVER + "/api/results", timeout=3)
    except Exception:
        raise SystemExit("詐欺チェッカーが動いていません。先に run_server.py を実行してください。")
    items = load_items()
    if not items:
        raise SystemExit("送れる音声がありません。data/eval_audio/ と data/eval_set.csv を確認してください。")
    while True:
        print("\n===== 留守電を選んでください (q で終了) =====")
        for i, it in enumerate(items, 1):
            name = it["audio"] or ("文字: " + it["text"][:24])
            print(f"  {i:2d}. {name}   番号 {it['number'] or '不明'}   [{it['category']}]")
        choice = input("番号 > ").strip()
        if choice.lower() in ("q", "quit", "exit", ""):
            break
        if not choice.isdigit() or not 1 <= int(choice) <= len(items):
            print("一覧の番号を入れてください")
            continue
        item = items[int(choice) - 1]
        print("判定中... (LED が青く点滅します)")
        t = time.time()
        try:
            res = post(item)
        except Exception as e:
            print(f"送信に失敗しました: {e}")
            continue
        print(f"\n  {res['message']}")
        print(f"  ({time.time() - t:.1f}秒  文字起こし {res.get('transcribe_sec')}秒)")
        if res.get("phrases"):
            print("  気になる語句: " + "、".join(res["phrases"]))
        if res.get("notified"):
            print("  → 家族の Slack に通知しました")


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "--server":
        SERVER = sys.argv[2]
    main()
