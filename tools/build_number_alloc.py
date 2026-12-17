"""総務省「電気通信番号指定状況」から、番号の先頭 → 割り当て先の電話会社 の表を作る。

  https://www.soumu.go.jp/main_sosiki/joho_tsusin/top/tel_number/number_shitei.html

出力: data/number_alloc.csv (列: prefix, carrier)。チェッカーはこの CSV だけを読む (ネット不要)。
表に無い番号 = 総務省がどの会社にも割り当てていない番号 (存在しない番号) と判断できる。

使い方 (PC か Pi で、年に1回程度更新すれば十分):
    pip install openpyxl xlrd
    python tools/build_number_alloc.py
出典: 総務省 電気通信番号指定状況 (政府標準利用規約に基づき加工して利用)
"""
import csv
import io
import re
import sys
import urllib.request
from pathlib import Path

PAGE = "https://www.soumu.go.jp/main_sosiki/joho_tsusin/top/tel_number/number_shitei.html"
BASE = "https://www.soumu.go.jp"
OUT = Path(__file__).resolve().parent.parent / "data" / "number_alloc.csv"
# ページ上の見出し → その直後の Excel を読む
SECTIONS = [r"（0120）", r"（0800）", r"（0570）", r"（0990）", r"（060）", r"（070）", r"（080）", r"（090）",
            r"特定IP電話番号（050）"] + [f"{d}から始まる市外局番" for d in range(1, 10)]


def fetch(url: str) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": "number-alloc-builder"})
    with urllib.request.urlopen(req, timeout=60) as r:
        return r.read()


def find_files(page: str) -> dict[str, str]:
    files = {}
    for label in SECTIONS:
        i = page.find(label)
        m = re.search(r'href="([^"]+\.xlsx?)"', page[i:]) if i >= 0 else None
        if not m:
            sys.exit(f"ページに {label} の Excel が見つかりません (ページの形が変わった可能性)")
        files[label] = BASE + m.group(1)
    return files


def z2h(s: str) -> str:
    return s.translate(str.maketrans("０１２３４５６７８９", "0123456789")).strip()


def rows_grid(data: bytes):
    """携帯・050・0120 などの表: 「番号」列 + 次の1桁 (0〜9) ごとの事業者名。"""
    import openpyxl
    ws = openpyxl.load_workbook(io.BytesIO(data), read_only=True).worksheets[0]
    out = {}
    for row in ws.iter_rows(values_only=True):
        head = z2h(str(row[0] or ""))
        if not head.isdigit():
            continue
        for d in range(10):
            name = (row[1 + d] or "") if len(row) > 1 + d else ""
            name = str(name).strip()
            if name and name not in ("-", "－"):
                out[head + str(d)] = name
    return out


def rows_fixed(data: bytes):
    """固定電話の表: 番号 (0+市外局番+市内局番), 事業者, 使用状況。"""
    import xlrd
    s = xlrd.open_workbook(file_contents=data).sheet_by_index(0)
    out = {}
    for i in range(s.nrows):
        r = s.row_values(i)
        num, carrier = z2h(str(r[1])), str(r[4]).strip()
        if num.isdigit() and carrier:
            out[num] = carrier
    return out


def collapse(table: dict[str, str]) -> dict[str, str]:
    """0〜9 の10個すべてが同じ会社なら、1桁短い先頭にまとめる (表を小さくする)。"""
    changed = True
    while changed:
        changed = False
        parents = {}
        for p in table:
            parents.setdefault(p[:-1], []).append(p)
        for parent, kids in parents.items():
            if len(kids) == 10 and len({table[k] for k in kids}) == 1 and parent not in table and len(parent) >= 3:
                table[parent] = table[kids[0]]
                for k in kids:
                    del table[k]
                changed = True
    return table


def main():
    page = fetch(PAGE).decode("cp932", "replace")
    date = re.search(r"令和\d+年\d+月\d+日時点", page)
    table = {}
    for label, url in find_files(page).items():
        data = fetch(url)
        part = rows_fixed(data) if url.endswith(".xls") else rows_grid(data)
        print(f"{label:14s} {len(part):6d} 件  {url}")
        table.update(part)
    table = collapse(table)
    OUT.parent.mkdir(parents=True, exist_ok=True)
    with OUT.open("w", newline="", encoding="utf-8") as f:
        f.write(f"# 総務省 電気通信番号指定状況 ({date.group(0) if date else '日付不明'}) から tools/build_number_alloc.py で作成\n")
        f.write("# prefix で始まる番号は carrier に割り当て済み (番号ポータビリティで今の会社は違うことがある)\n")
        w = csv.writer(f)
        w.writerow(["prefix", "carrier"])
        for p in sorted(table):
            w.writerow([p, table[p]])
    print(f"-> {OUT} ({len(table)} 行)")


if __name__ == "__main__":
    main()
