"""自動ブロックリスト: 危険と判定した番号を覚えておき、次に同じ番号から来たら最初から危険扱いにする。

- 手で管理する data/blacklist.csv とは別のファイル (data/auto_blocklist.csv) に書く。
  自動で入った番号だけを、キーパッドや画面から外せる (誤検知の取り消し)。
- 形式は blacklist.csv と同じ (列: number, note) なので、照合は load_blacklist() をそのまま使う。
- iPhone の着信そのものは止められない。ここでの「ブロック」は「次から即、危険と表示・通知する」という意味。
"""
import csv
import threading
from datetime import datetime

from . import config
from .number_check import load_blacklist, normalize

PREFIX = "自動ブロック"
_lock = threading.Lock()


def load() -> dict[str, str]:
    return load_blacklist(config.AUTO_BLOCK_CSV)


def _write(rows: dict[str, str]) -> None:
    path = config.AUTO_BLOCK_CSV
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8") as f:
        f.write("# 自動ブロックリスト (危険度が高かった番号を自動で追加)。解除はキーパッド C→番号→# か画面の「解除」\n")
        w = csv.writer(f)
        w.writerow(["number", "note"])
        for n, note in rows.items():
            w.writerow([n, note])


def add(number: str, risk: int) -> bool:
    """追加したら True。番号なし・既に登録済みなら False。"""
    n = normalize(number)
    if not n:
        return False
    with _lock:
        rows = load()
        if n in rows:
            return False
        rows[n] = f"{PREFIX} {datetime.now():%Y-%m-%d} 危険度{risk}"
        _write(rows)
    return True


def remove(number: str) -> bool:
    """外したら True。自動ブロックリストに無ければ False (手動の blacklist.csv は触らない)。"""
    n = normalize(number)
    with _lock:
        rows = load()
        if n not in rows:
            return False
        del rows[n]
        _write(rows)
    return True


def is_blocked(number: str) -> bool:
    n = normalize(number)
    return bool(n) and n in load()
