"""判定前の文字の正規化: 繁体字 → 簡体字。

Whisper は中国語を繁体字 (請按・資格・將) で書き起こすことがあるが、学習データの中国語は簡体字
(请按・资格・将) なので、同じ言葉が別の文字列になって手掛かりが効かなくなる。実際の入管かたりの
留守電で確認した。学習データと判定するテキストの両方に同じ変換をかけてそろえる。
日本語の漢字も一部変わる (連絡→连络) が、両方に同じ変換をかけるので分類器には影響しない。

opencc (opencc-python-reimplemented, 純 Python) が無ければ何もしない。
"""
_cc = None
_warned = False


def to_simplified(text: str) -> str:
    global _cc, _warned
    if _cc is None:
        try:
            from opencc import OpenCC
            _cc = OpenCC("t2s")
        except Exception:
            if not _warned:
                print("[textnorm] opencc が無いので繁体字→簡体字の変換をしません (pip install opencc-python-reimplemented)")
                _warned = True
            return text
    return _cc.convert(text)
