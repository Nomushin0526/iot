"""判定の流れ: 文字起こし → 番号判定 → 内容判定 → 危険度 → (通知) → ログ。

ハードウェアに依存しないので、評価スクリプトやPCでのテストからも呼べる。
"""
import threading
import time
import uuid
from datetime import datetime

from . import config, logbook, notify
from .content_check import check_content
from .number_check import check_number, load_blacklist
from .risk import combine, level

_lock = threading.Lock()  # Whisper は同時に1件ずつ (Pi のCPU・メモリを使い切るため)


def run_check(audio_path: str | None = None, number: str = "", source: str = "api",
              text: str | None = None, auto_notify: bool = True, save: bool = True,
              content_backend: str | None = None) -> dict:
    """audio_path か text のどちらか (または両方なし=番号のみ) を受け取り、結果の dict を返す。"""
    with _lock:
        t0 = time.time()
        result = {
            "id": uuid.uuid4().hex[:8],
            "time": datetime.now().isoformat(timespec="seconds"),
            "source": source,
            "number": number,
        }

        if audio_path:
            from .transcribe import transcribe
            tr = transcribe(audio_path)
            text = tr.text
            result.update(language=tr.language, language_prob=tr.language_prob, audio_sec=tr.audio_sec,
                          transcribe_sec=tr.elapsed_sec, whisper_model=tr.model)
            print(f"[whisper] {tr.audio_sec}s audio -> {tr.elapsed_sec}s ({tr.model}, {tr.language})")
        result["transcript"] = text or ""

        from . import blocklist
        lists = {**blocklist.load(), **load_blacklist(config.BLACKLIST_CSV)}  # 手動リストのメモを優先
        nr = check_number(number, lists)
        result.update(number=nr.number, number_score=nr.score, number_reasons=nr.reasons, number_kind=nr.kind,
                      number_carrier=nr.carrier, number_country=nr.country, number_country_code=nr.country_code)

        if text is not None:
            cr = check_content(text, content_backend)
            result.update(content_score=cr.score, phrases=cr.phrases, content_reasons=cr.reasons,
                          content_backend=cr.backend, content_error=cr.error, evidence=cr.evidence)
            content_score = cr.score
        else:
            content_score = None  # 番号のみ (キーパッド入力)

        risk = combine(nr.score, content_score, blacklisted=nr.kind == "blacklist")
        result.update(risk=risk, level=level(risk), notified=False, blocked_added=False)
        from . import advice
        result["advice"] = advice.build(result)

        # 自動ブロック: 話の内容まで見て危険と出た番号だけ (番号だけの判定では入れない。国際電話を全部入れてしまうため)
        if (config.AUTO_BLOCK and content_score is not None and risk >= config.AUTO_BLOCK_THRESHOLD
                and nr.kind != "blacklist" and nr.number):
            result["blocked_added"] = blocklist.add(nr.number, risk)
            if result["blocked_added"]:
                print(f"[block] 自動ブロックに追加 (危険度 {risk})")
        elif config.AUTO_BLOCK and content_score is not None and risk >= config.AUTO_BLOCK_THRESHOLD:
            # ブロックしなかった理由も残す (「動いていない」のか「対象外」なのかが分かるように)
            result["block_skipped"] = ("番号が分からないためブロックできませんでした" if not nr.number
                                       else "危険番号リストに登録済みの番号です" if nr.kind == "blacklist" else "")
            if result["block_skipped"]:
                print(f"[block] {result['block_skipped']} (危険度 {risk})")

        if auto_notify and risk >= config.NOTIFY_THRESHOLD:
            ok, info = notify.send_slack(notify.build_message(result))
            result["notified"] = ok
            result["notify_info"] = info
            print(f"[notify] auto (危険度 {risk}) -> {'送信成功' if ok else '送信失敗'} ({info})")
        result["total_sec"] = round(time.time() - t0, 1)
        print(f"[check] {source}: 危険度 {risk} ({result['level']}) 番号={nr.kind} "
              f"内容={result.get('content_score', '-')} ({result.get('content_backend', '番号のみ')}) {result['total_sec']}s")

        if save:
            logbook.append(result)
        return result
