"""Slack Incoming Webhook で家族に通知する (標準ライブラリのみ)。"""
import json
import urllib.request

from . import config
from .number_check import mask
from .gloss import is_foreign, with_gloss
from .risk import LEVEL_JA, explain


BACKEND_JA = {"classifier": "学習モデル", "keyword": "キーワード", "ollama": "Gemma (Ollama)",
              "anthropic": "Claude API", "openai": "OpenAI API"}


def excerpts(transcript: str, phrases: list[str], width: int = 15, limit: int = 2) -> list[str]:
    """怪しい語句の前後の文を切り出し、語句を太字にする。名前・番号は伏せ字にする。"""
    from .content_check import mask_pii
    out = []
    for p in phrases:
        i = transcript.find(p)
        if i < 0:
            continue
        before = transcript[max(0, i - width):i]
        after = transcript[i + len(p):i + len(p) + width]
        out.append(f"…{mask_pii(before)}*{p}*{mask_pii(after)}…")
        if len(out) >= limit:
            break
    return out


def build_message(result: dict, manual: bool = False) -> str:
    """家族向けの通知文。危険度だけでなく「どこを見てそう判定したか」の内訳も書く。"""
    number = result.get("number", "")
    shown = number if config.SLACK_SHOW_NUMBER else mask(number, show_last=2)
    icon = {"red": ":rotating_light:", "yellow": ":warning:", "green": ":white_check_mark:"}[result["level"]]
    lines = [
        f"{icon} *留守電チェック: 危険度 {result['risk']}/9 ({LEVEL_JA[result['level']]})*"
        + ("  ※ボタンから手動通知" if manual else ""),
        f"番号: {shown or '不明'}",
    ]
    if result.get("number_country"):
        lines.append(f"発信国: *{result['number_country']}*（国番号 +{result['number_country_code']}）")

    lines.append("")
    lines.append("*判定の内訳*")
    lines.append(f"・番号 {result.get('number_score', 0):.2f}点: "
                 + (" / ".join(result.get("number_reasons", [])) or "-"))
    content_score = result.get("content_score")
    if content_score is None:
        lines.append("・内容: 音声なし（番号だけで判定）")
    else:
        foreign = is_foreign(result)
        backend = BACKEND_JA.get(result.get("content_backend", ""), result.get("content_backend", ""))
        reasons = [r for r in result.get("content_reasons", []) if not r.startswith("学習モデルが反応した")]
        lines.append(f"・内容 {content_score:.2f}点（{backend}）" + (": " + " / ".join(reasons[:3]) if reasons else ""))
        if result.get("evidence"):
            ev = result["evidence"]
            ev = [t for t in ev if not any(t != u and t in u for u in ev)]  # 「を押」と「番を押」なら長い方だけ
            fmt = with_gloss if foreign else (lambda t: f"「{t}」")
            lines.append("　学習モデルが反応した文字列: " + "・".join(fmt(t) for t in ev[:5]))
        if result.get("phrases"):
            fmt = with_gloss if foreign else (lambda t: f"「{t}」")
            lines.append("　怪しい語句: " + "、".join(fmt(p) for p in result["phrases"][:5]))
            if config.SLACK_SHOW_EXCERPT:
                for ex in excerpts(result.get("transcript", ""), result["phrases"]):
                    lines.append(f"　　{ex}")
    lines.append("・計算: " + explain(result.get("number_score", 0), content_score,
                                    result.get("number_kind") == "blacklist", result["risk"]))

    if result.get("blocked_added"):
        lines.append("")
        lines.append(":no_entry: この番号を自動ブロックリストに入れました。次に同じ番号から来たら最初から危険と表示します。"
                     "間違いなら Pi のキーパッドで C → # （直前の番号）か、結果画面の「ブロック解除」で外せます。")
    if result.get("block_skipped"):
        lines.append("")
        lines.append(f":information_source: 自動ブロック: {result['block_skipped']}")
    adv = result.get("advice") or {}
    if adv.get("callback_warnings"):
        lines.append("")
        lines.extend(f":telephone_receiver: {w}" for w in adv["callback_warnings"])
    if result["level"] != "green" and (adv.get("types") or result["level"] == "red"):
        lines.append("")
        if adv.get("types"):
            lines.append("*似ている手口:* " + " / ".join(adv["types"]))
            lines.extend(f"・{n}" for n in adv.get("never", []))
            lines.append("*こうしてください*")
            lines.extend(f"・{a}" for a in adv.get("actions", [])[:5])
        lines.append("・" + (adv.get("common") or "折り返す前に、本人に電話して確認してください。"))
    return "\n".join(lines)


def build_unblock_message(number: str) -> str:
    shown = number if config.SLACK_SHOW_NUMBER else mask(number, show_last=2)
    return f":white_check_mark: 番号 {shown} の自動ブロックを解除しました（誤検知の取り消し）。"


def send_slack(text: str) -> tuple[bool, str]:
    """Webhook URL があればそれで、なければ Bot トークン + チャンネル ID で送る。"""
    if config.SLACK_WEBHOOK_URL:
        return _post(config.SLACK_WEBHOOK_URL, {"text": text}, headers={})
    if config.SLACK_BOT_TOKEN and config.SLACK_CHANNEL:
        return _post("https://slack.com/api/chat.postMessage",
                     {"channel": config.SLACK_CHANNEL, "text": text},
                     headers={"Authorization": f"Bearer {config.SLACK_BOT_TOKEN}"}, api=True)
    return False, "Slack の設定がありません (.env に SLACK_WEBHOOK_URL か SLACK_BOT_TOKEN + SLACK_CHANNEL)"


# chat.postMessage のよくあるエラーと直し方
API_ERROR_HINTS = {
    "not_in_channel": "Bot がチャンネルに入っていない → Slack でそのチャンネルを開き「/invite @Botの名前」",
    "channel_not_found": "チャンネル ID が違う、または Bot が見られない非公開チャンネル → ID を確認し Bot を招待",
    "missing_scope": "Bot に chat:write 権限がない → アプリ設定の OAuth & Permissions で追加して再インストール",
    "invalid_auth": "トークンが違う・無効 → .env の SLACK_BOT_TOKEN を確認 (xoxb- で始まるもの)",
    "token_revoked": "トークンが無効化されている → アプリを再インストールして新しいトークンを使う",
    "not_authed": "トークンが送られていない → .env の SLACK_BOT_TOKEN を確認",
}


def _post(url: str, payload: dict, headers: dict, api: bool = False) -> tuple[bool, str]:
    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode(),
        headers={"Content-Type": "application/json; charset=utf-8", **headers},
    )
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            body = r.read().decode("utf-8", "replace")
            if not api:
                return r.status == 200, f"HTTP {r.status}"
            data = json.loads(body)  # Web API はエラーでも HTTP 200 で {"ok": false, "error": ...} を返す
            if data.get("ok"):
                return True, "HTTP 200 (Bot)"
            err = data.get("error", "unknown")
            return False, f"{err}: {API_ERROR_HINTS.get(err, 'Slack API のエラー')}"
    except Exception as e:
        return False, f"{type(e).__name__}: {e}"


if __name__ == "__main__":
    # テスト送信: リポジトリ直下で `python -m checker.notify`
    # .env の SLACK_WEBHOOK_URL に、危険度8の例と同じ形のメッセージを1通送る
    sample = {
        "risk": 8, "level": "red", "number": "+8612345678",
        "number_reasons": ["国際電話 (国番号 +861…)"],
        "content_reasons": ["還付金・払い戻し", "ATMへの誘導"],
        "phrases": ["還付金", "ATM", "本日中"],
    }
    text = "【テスト送信】詐欺チェッカーからの通知テストです\n" + build_message(sample)
    print(text, "\n")
    ok, info = send_slack(text)
    print("送信成功" if ok else "送信失敗", f"({info})")
