"""巧妙な詐欺に引っかからないための工夫: 手口の見分けと、手口ごとの具体的な行動の助言。

危険度の数字だけだと「じゃあどうすればいいか」が分からないので、
- 留守電がどの手口に似ているか (親族かたり・警察/銀行かたり・還付金・架空請求・国際電話) を示し、
- その手口で「絶対にない」ことと、取るべき行動 (かけ直し先・合言葉・相談窓口) を出す。
- 留守電の中で「この番号に折り返して」と別の番号を指定してくる手口 (相手の番号を隠す巧妙なやり方) も見つける。
危険度の計算 (risk.py) には入れていない (評価の数字を変えないため)。表示と通知だけに使う。

相談先の番号は警察庁・国民生活センターの案内による (2026年12月確認):
  #9110 警察相談専用電話 / 188 消費者ホットライン / 0120-210-364 国際電話不取扱受付センター
"""
import re
from dataclasses import dataclass, field

from .content_check import KEYWORDS
from .number_check import check_number, mask


@dataclass
class ScamType:
    key: str
    name: str
    labels: tuple[str, ...]          # content_check.KEYWORDS のラベルのどれかに当たったらこの手口
    pattern: str                     # KEYWORDS にない言い回し
    never: str                       # 「本物は絶対にこうしない」
    actions: list[str] = field(default_factory=list)


TYPES = [
    ScamType("family", "親族・知人をかたる (オレオレ詐欺)",
             ("番号変更(親族かたり)", "示談・紛失したお金", "名乗らない身内", "口止め"),
             r"(母さん|父さん|ばあちゃん|じいちゃん|おふくろ|親父).{0,20}(お金|金|助けて|困って)|会社.{0,6}(穴|損)|妊娠|事故(を|に).{0,6}(起こし|遭)",
             "本物の家族が「新しい番号」から、お金の話や「誰にも言わないで」と頼むことはまずありません。",
             ["留守電の番号ではなく、前から登録してある本人の番号にかけて確かめる",
              "家族で決めた合言葉 (本人しか知らない質問) を聞く",
              "お金を渡す・振り込む前に、必ず別の家族に相談する"]),
    ScamType("police", "警察・銀行・役所をかたる (預貯金・キャッシュカード詐欺)",
             ("カード・暗証番号", "口座の犯罪利用", "逮捕・訴訟の脅し"),
             r"(警察|刑事|検察|金融庁|銀行協会|全銀協).{0,15}(確認|捜査|調べ)|カードを?(預か|交換|封筒)",
             "警察・銀行・役所が、キャッシュカードを預かったり暗証番号を聞いたりすることは絶対にありません。",
             ["家に来ると言われても、カードや暗証番号を渡さない",
              "名乗った警察署・銀行の番号は自分で調べてかけ直す (留守電の番号にはかけない)",
              "迷ったら警察相談専用電話 #9110 へ"]),
    ScamType("refund", "還付金詐欺",
             ("還付金・払い戻し", "ATMへの誘導"),
             r"医療費.{0,8}(戻|返)|保険料.{0,8}(戻|返)",
             "ATM を操作してお金が戻ってくることはありません。役所が ATM に行くよう頼むこともありません。",
             ["ATM に行かない・電話しながら ATM を操作しない",
              "役所には、広報誌や公式サイトで調べた番号でかけ直す"]),
    ScamType("billing", "架空請求・料金未納",
             ("未納・未払い", "電子マネー購入の要求", "電話停止の予告"),
             r"(有料|サイト|動画).{0,10}(料金|利用料)|訴訟.{0,6}(最終|通知)",
             "電子マネーやギフトカードで支払わせる請求は詐欺です。「今日中」「2時間後に停止」と急かすのも手口です。",
             ["払う前に、契約している会社の公式の番号に自分で問い合わせる",
              "消費者ホットライン 188 に相談する"]),
    ScamType("intl", "国際電話・自動音声 (大使館・入管・宅配をかたる)",
             ("大使館・入管・国際宅配", "中国語の詐欺定型句", "英語: 脅し・番号を押す指示", "英語: 社会保障番号・個人情報"),
             r"",
             "大使館・入管・税関・宅配会社が、自動音声で「1を押してください」と言ってくることはありません。",
             ["ボタンを押さない・かけ直さない (つながると高い通話料や個人情報を取られる)",
              "国際電話を使わない固定電話なら、国際電話不取扱受付センター 0120-210-364 (無料) で着信を止められる。"
              "携帯は警察庁推奨の迷惑電話対策アプリ"]),
    ScamType("support", "サポート詐欺・当選詐欺",
             ("英語: サポート詐欺", "英語: 当選・ギフトカード", "英語: 返金・不正利用"),
             r"ウイルス(に|が).{0,6}感染|当選しました|賞金",
             "パソコンのウイルスや当選を、知らない番号の電話で知らせてくることはありません。",
             ["遠隔操作のソフトを入れない・ギフトカードを買わない", "消費者ホットライン 188 に相談する"]),
]
COMMON = "留守電の番号には折り返さないでください。確かめたいときは、名乗った会社・役所の番号を自分で調べてかけてください。"

# 留守電の中で読み上げた電話番号 (「03-1234-5678」「090 1234 5678」「0120…」「+81…」)
_PHONE = re.compile(r"(?<!\d)(\+?\d[\d\-ー－ ]{8,15}\d)(?!\d)")
_CALLBACK_WORDS = re.compile(r"折り?返し|かけ直|ご?連絡(を|ください)|までお?電話|お?電話(を|して)?(ください|下さい|ちょうだい)|电话|回电|call (us )?back|call .{0,10}at")


def detect_types(text: str) -> list[ScamType]:
    """留守電の文字起こしがどの手口に似ているか (当たったものを全部、TYPES の順で)。"""
    if not text:
        return []
    labels = {label for pat, _w, label in KEYWORDS if re.search(pat, text, re.IGNORECASE)}
    return [t for t in TYPES
            if labels & set(t.labels) or (t.pattern and re.search(t.pattern, text, re.IGNORECASE))]


def callback_numbers(text: str, caller: str = "") -> list[dict]:
    """留守電の中で指定された折り返し先の番号。発信元と違う番号を指定するのは、相手を隠す手口のことがある。"""
    if not text or not _CALLBACK_WORDS.search(text):
        return []
    caller_digits = re.sub(r"\D", "", caller or "")
    out = []
    for m in _PHONE.finditer(text):
        raw = re.sub(r"[ー－ ]", "-", m.group(1)).strip("-")
        nr = check_number(raw, {})
        if not nr.number or len(re.sub(r"\D", "", nr.number)) < 10:
            continue
        digits = re.sub(r"\D", "", nr.number)
        out.append({"number": nr.number, "score": nr.score, "kind": nr.kind,
                    "reasons": nr.reasons, "same_as_caller": bool(caller_digits) and digits == caller_digits})
    return out


def build(result: dict) -> dict:
    """結果 (pipeline の dict) から助言を作る。音声なし (番号だけ) のときは国際電話などの番号の手口だけ。"""
    text = result.get("transcript") or result.get("text") or ""
    types = detect_types(text)
    if result.get("number_kind") == "international" and not any(t.key == "intl" for t in types):
        types.append(next(t for t in TYPES if t.key == "intl"))
    cbs = callback_numbers(text, result.get("number", ""))
    warnings = []
    for cb in cbs:
        # 病院や宅配も「〇〇までお電話ください」と言うので、安全 (緑) の判定では警告しない
        if cb["same_as_caller"] or result.get("level") == "green":
            continue
        note = "、".join(r for r in cb["reasons"] if not r.startswith("割り当て先"))
        warnings.append(f"留守電の中で、かけてきた番号とは別の番号 ({mask(cb['number'], show_last=2)}) に折り返すよう言っています"
                        + (f" — その番号は {note}" if note else "")
                        + "。折り返さないでください。")
    return {"types": [t.name for t in types], "never": [t.never for t in types],
            "actions": list(dict.fromkeys(a for t in types for a in t.actions)),
            "callback_warnings": warnings, "common": COMMON}
