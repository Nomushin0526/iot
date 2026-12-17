"""電話番号の判定: 危険番号リスト (CSV) との照合 + ルール。スコアは 0〜1。"""
import csv
import re
from dataclasses import dataclass, field
from pathlib import Path

from .countries import country_of


@dataclass
class NumberResult:
    number: str            # 正規化後 (例: 0501234567, +12025550100)
    score: float
    reasons: list[str] = field(default_factory=list)
    kind: str = "unknown"  # international / ip_phone / mobile / toll_free / landline / hidden / invalid
    carrier: str = ""      # 総務省の番号指定状況での割り当て先 (例: ソフトバンク株式会社)
    country: str = ""      # 国際電話のときの国・地域名 (例: アメリカ・カナダ)
    country_code: str = "" # 国番号 (例: 1, 86, 1-876)


def normalize(raw: str) -> str:
    """全角→半角、記号除去。+81 は国内表記 (0始まり) に直す。"""
    s = (raw or "").translate(str.maketrans("０１２３４５６７８９＋－ー（）　", "0123456789+--() "))
    s = s.strip()
    plus = s.startswith("+")
    digits = re.sub(r"\D", "", s)
    if plus:
        if digits.startswith("81"):
            return "0" + digits[2:]
        return "+" + digits
    return digits


def mask(number: str, show_last: int = 0) -> str:
    """ログ・通知用に伏せる。ルール判定に使う先頭(国番号/050等)だけ残す。"""
    n = normalize(number)
    if not n:
        return ""
    head = 3 if n.startswith("+") else 4 if n[:2] in ("05", "01", "00") else 3
    tail = n[-show_last:] if show_last else ""
    return n[:head] + "*" * max(0, len(n) - head - len(tail)) + tail


def load_blacklist(path: Path) -> dict[str, str]:
    """CSV (列: number, note)。# で始まる行はコメント。"""
    out = {}
    if not path.exists():
        return out
    with path.open(encoding="utf-8") as f:
        rows = (line for line in f if line.strip() and not line.lstrip().startswith("#"))
        for row in csv.DictReader(rows):
            n = normalize(row.get("number", ""))
            if n:
                out[n] = (row.get("note") or "").strip()
    return out


ALLOC_CSV = Path(__file__).resolve().parent.parent / "data" / "number_alloc.csv"
_alloc: dict[str, str] | None = None


def load_alloc() -> dict[str, str]:
    """総務省「電気通信番号指定状況」から作った 先頭 → 割り当て先 の表 (tools/build_number_alloc.py)。"""
    global _alloc
    if _alloc is None:
        _alloc = {}
        if ALLOC_CSV.exists():
            with ALLOC_CSV.open(encoding="utf-8") as f:
                rows = (line for line in f if line.strip() and not line.startswith("#"))
                _alloc = {r["prefix"]: r["carrier"] for r in csv.DictReader(rows)}
    return _alloc


def carrier_of(number: str) -> str | None:
    """国内番号の割り当て先。表に無ければ None (=どの会社にも割り当てられていない番号)。"""
    table = load_alloc()
    for length in range(min(8, len(number)), 2, -1):
        if number[:length] in table:
            return table[number[:length]]
    return None


def check_number(raw: str, blacklist: dict[str, str]) -> NumberResult:
    n = normalize(raw)
    rules: list[tuple[float, str, str]] = []  # (score, kind, reason)

    if not n:
        return NumberResult("", 0.5, ["番号が不明 (非通知・未入力)"], "hidden")
    if n in blacklist:
        note = blacklist[n]
        rules.append((1.0, "blacklist", "危険番号リストに一致" + (f" ({note})" if note else "")))

    country = country_of(n)
    if n.startswith("+") or n.startswith("010"):
        where = f"{country[1]} +{country[0]}" if country else "国番号不明"
        rules.append((0.8, "international", f"国際電話 ({where})"))
    elif n.startswith("050"):
        rules.append((0.5, "ip_phone", "050 (IP電話。詐欺で使われやすい)"))
    elif n.startswith(("0120", "0800")):
        rules.append((0.2, "toll_free", "フリーダイヤル"))
    elif n.startswith("0570"):
        rules.append((0.2, "navi_dial", "ナビダイヤル (0570)"))
    elif n.startswith("0990"):
        rules.append((0.5, "premium", "有料情報サービス (0990。かけ直すと高額になる)"))
    elif n.startswith(("060", "070", "080", "090")):
        rules.append((0.1, "mobile", "携帯電話"))
    elif n.startswith("0"):
        rules.append((0.1, "landline", "固定電話"))

    if not n.startswith("+") and not n.startswith("010") and not (10 <= len(n) <= 11):
        rules.append((0.3, "invalid", f"国内番号として桁数が不自然 ({len(n)}桁)"))

    # 総務省の番号指定状況と照合: どの会社にも割り当てられていない番号は、存在しない (偽装の可能性がある) 番号
    carrier = ""
    domestic = n.startswith("0") and not n.startswith(("00", "010")) and 10 <= len(n) <= 11
    if domestic and load_alloc():
        found = carrier_of(n)
        if found is None:
            rules.append((0.6, "unassigned", "総務省がどの電話会社にも割り当てていない番号 (存在しない番号・偽装の可能性)"))
        else:
            carrier = found
            rules.append((0.0, "assigned", f"割り当て先: {found}"))

    if not rules:
        return NumberResult(n, 0.3, ["判別できない番号"], "unknown")
    score = max(r[0] for r in rules)
    kind = max(rules, key=lambda r: r[0])[1]
    return NumberResult(n, score, [r[2] for r in rules], kind, carrier=carrier,
                        country=country[1] if country else "", country_code=country[0] if country else "")
