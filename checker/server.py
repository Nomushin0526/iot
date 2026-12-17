"""受信サーバー + ハードウェア制御。

  POST /check        iPhoneショートカットから音声(file)と番号(number)を受け取って判定
  GET  /             判定結果の画面 (根拠の語句を赤くハイライト)
  GET  /api/results  直近の結果 (JSON)
  POST /notify/{id}  画面から手動でSlack通知
  POST /unblock/{id} 画面から自動ブロックを解除 (誤検知の取り消し)
  GET  /api/blocklist 自動ブロック中の番号 (伏せ字)

起動: リポジトリ直下で `python run_server.py` (Thonnyなら run_server.py を開いて実行)
"""
import html
import re
import shutil
import threading
import uuid
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, File, Form, Header, HTTPException, UploadFile
from fastapi.responses import HTMLResponse, JSONResponse

from . import blocklist, config, logbook, notify
from .pipeline import run_check
from .gloss import gloss, is_foreign
from .number_check import mask
from .risk import LEVEL_JA, explain


# ---------------------------------------------------------------- ハードウェア
class Hardware:
    """パネル表示・通知ボタン・キーパッドをまとめて管理する。"""

    def __init__(self, real: bool):
        from . import hardware as hw
        if not real:
            hw.use_mock_pins()
        self.hw = hw
        self.panel = hw.Panel()
        self.button = hw.NotifyButton(on_press=self.manual_notify, on_hold=self.reset)
        self.keypad = hw.Keypad(on_key=self.on_key)
        self.buffer = ""
        self.unblock_mode = False  # C を押すと「ブロック解除」の入力になる
        self.last_result: dict | None = None
        self.keypad.start()
        self.panel.show_char("-")  # 起動完了の合図

    # --- 表示
    def show_result(self, result: dict):
        self.last_result = result
        self.panel.show_risk(result["risk"])

    def reset(self):
        """ボタン長押し: 表示を消す。"""
        self.buffer = ""
        self.last_result = None
        self.panel.clear()
        self.panel.show_char("-")
        print("[button] reset")

    def manual_notify(self):
        """ボタン短押し: 最後の結果を家族に通知。"""
        r = self.last_result
        if r is None:
            print("[button] 通知する結果がありません")
            return
        ok, info = notify.send_slack(notify.build_message(r, manual=True))
        print(f"[button] manual notify -> {ok} ({info})")
        if ok:
            logbook.update_notified(r["id"])
            r["notified"] = True
            # 送信できたことを青く一瞬光らせて知らせる
            self.panel.set_color("blue")
            threading.Timer(0.5, lambda: self.panel.show_risk(r["risk"])).start()

    # --- キーパッド: 数字を打って # で判定、* でクリア、D で1文字消す、A は「+」
    #     C → 番号 → # でその番号のブロック解除 (番号を打たずに C → # なら直前の結果の番号)
    def on_key(self, key: str):
        if key == "C":
            self.unblock_mode, self.buffer = True, ""
            self.panel.show_char("C")
            self.panel.set_color("blue")
        elif key == "#" and self.unblock_mode:
            number, self.buffer, self.unblock_mode = self.buffer, "", False
            if not number and self.last_result:
                number = self.last_result.get("number", "")
            threading.Thread(target=self._unblock, args=(number,), daemon=True).start()
        elif key.isdigit() or key == "A":
            self.buffer += "+" if key == "A" else key
            self.panel.show_char(key if key.isdigit() else "P")
            self.panel.set_color("blue")
        elif key == "D":
            self.buffer = self.buffer[:-1]
            self.panel.show_char(self.buffer[-1] if self.buffer and self.buffer[-1].isdigit() else "-")
        elif key == "*":
            self.buffer, self.unblock_mode = "", False
            if self.last_result:
                self.panel.show_risk(self.last_result["risk"])
            else:
                self.panel.clear()
                self.panel.show_char("-")
        elif key == "#":
            number, self.buffer = self.buffer, ""
            if not number:
                return
            print(f"[keypad] check number ({len(number)} digits)")
            threading.Thread(target=self._check_number, args=(number,), daemon=True).start()
        elif key == "B" and self.last_result:  # 最後の結果をもう一度表示
            self.panel.show_risk(self.last_result["risk"])
        print(f"[keypad] {key}  buffer={'*' * len(self.buffer)}")

    def _unblock(self, number: str):
        ok = unblock_number(number)
        print(f"[keypad] unblock -> {'解除しました' if ok else '自動ブロックに無い番号です'}")
        if ok:
            self.panel.show_char("-")
            self.panel.set_color("green")
        else:
            self.panel.error()

    def _check_number(self, number: str):
        self.panel.busy()
        try:
            self.show_result(run_check(number=number, source="keypad"))
        except Exception as e:
            print(f"[keypad] error: {e}")
            self.panel.error()

    def close(self):
        self.keypad.close()
        self.button.close()
        self.panel.close()


HW: Hardware | None = None


def _warm_up_whisper():
    try:
        from .transcribe import get_model
        get_model()
    except Exception as e:
        print(f"[whisper] warm-up failed: {e}")


@asynccontextmanager
async def lifespan(app: FastAPI):
    global HW
    try:
        HW = Hardware(real=config.USE_HARDWARE)
        print(f"[hw] ready ({'GPIO' if config.USE_HARDWARE else 'mock pins'})")
    except Exception as e:  # 配線・権限の問題があってもサーバー自体は動かす
        print(f"[hw] disabled: {type(e).__name__}: {e}")
        HW = None
        if config.USE_HARDWARE:
            from . import hardware as hw
            busy = hw.find_busy_pins()
            for b in busy:
                print(f"[hw]   使用中: {b}")
            if busy:
                print("[hw]   hw_test.py や前回のサーバーが動いていないか確認してください "
                      "(ps aux | grep python)")
    threading.Thread(target=_warm_up_whisper, daemon=True).start()
    yield
    if HW:
        HW.close()  # 表示を消してからピンを手放す (595 は最後の表示を保持し続けるため)
        print("[hw] cleared")


app = FastAPI(title="留守電 詐欺チェッカー", lifespan=lifespan)


def _auth(token: str | None):
    if config.CHECK_TOKEN and token != config.CHECK_TOKEN:
        raise HTTPException(status_code=401, detail="token が違います")


# ---------------------------------------------------------------- API
@app.post("/check")
def check(
    file: UploadFile | None = File(None),
    number: str = Form(""),
    text: str = Form(""),
    token: str = Form(""),
    form: str = Form(""),
    x_token: str | None = Header(None),
):
    """iPhoneショートカット「URLの内容を取得」(方法: POST, 本文: フォーム) から呼ぶ。
    音声の代わりに text (文字起こし済みの文) を送ると、文字起こしを飛ばして内容判定する (動作確認用)。"""
    _auth(x_token or token)
    audio_path = None
    if file is not None and file.filename:
        config.UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
        suffix = Path(file.filename).suffix or ".m4a"
        audio_path = config.UPLOAD_DIR / f"{uuid.uuid4().hex}{suffix}"
        with audio_path.open("wb") as f:
            shutil.copyfileobj(file.file, f)

    if HW:
        HW.panel.busy()
    try:
        result = run_check(audio_path=str(audio_path) if audio_path else None, number=number,
                           text=text if (text and not audio_path) else None,
                           source="iphone" if audio_path else "text" if text else "api")
    except Exception as e:
        if HW:
            HW.panel.error()
        print(f"[check] error: {type(e).__name__}: {e}")
        if form:
            return HTMLResponse(f'<meta charset="utf-8"><p>判定に失敗しました: {html.escape(str(e))}</p><a href="/">戻る</a>',
                                status_code=500)
        return JSONResponse({"error": str(e), "message": "判定に失敗しました"}, status_code=500)
    finally:
        if audio_path and not config.KEEP_AUDIO:
            audio_path.unlink(missing_ok=True)
    if HW:
        HW.show_result(result)
    if form:  # ブラウザの入力欄から送ったときは結果画面に戻る
        return HTMLResponse('<meta http-equiv="refresh" content="0;url=/">判定しました')

    message = f"危険度 {result['risk']}/9（{LEVEL_JA[result['level']]}）"
    if result.get("content_reasons"):
        message += "\n" + " / ".join(result["content_reasons"][:3])
    if result["notified"]:
        message += "\n家族に通知しました"
    if result.get("blocked_added"):
        message += "\nこの番号を自動ブロックしました"
    elif result.get("block_skipped"):
        message += "\n自動ブロック: " + result["block_skipped"]
    adv = result.get("advice") or {}
    if adv.get("types") and result["level"] != "green":
        message += "\n似ている手口: " + " / ".join(adv["types"])
    for w in adv.get("callback_warnings", []):
        message += "\n" + w
    return {"message": message, **{k: result.get(k) for k in (
        "id", "risk", "level", "notified", "blocked_added", "number_reasons", "content_score", "content_reasons",
        "phrases", "transcribe_sec", "total_sec", "advice")}}


@app.get("/api/results")
def results(n: int = 20):
    return logbook.recent(n)


@app.post("/notify/{result_id}")
def notify_manual(result_id: str, token: str = Form(""), x_token: str | None = Header(None)):
    _auth(x_token or token)
    r = next((r for r in logbook.recent(200) if r["id"] == result_id), None)
    if r is None:
        raise HTTPException(404, "結果が見つかりません")
    ok, info = notify.send_slack(notify.build_message(r, manual=True))
    if ok:
        logbook.update_notified(result_id)
    return {"ok": ok, "info": info}


def unblock_number(number: str) -> bool:
    """自動ブロックから外して家族にも知らせる (キーパッドと画面の共通処理)。"""
    if not blocklist.remove(number):
        return False
    ok, info = notify.send_slack(notify.build_unblock_message(number))
    print(f"[block] 解除しました (Slack: {'送信' if ok else info})")
    return True


@app.post("/unblock/{result_id}")
def unblock(result_id: str, token: str = Form(""), x_token: str | None = Header(None)):
    _auth(x_token or token)
    r = next((r for r in logbook.recent(200) if r["id"] == result_id), None)
    if r is None:
        raise HTTPException(404, "結果が見つかりません")
    ok = unblock_number(r.get("number", ""))
    return HTMLResponse('<meta http-equiv="refresh" content="0;url=/">' + ("解除しました" if ok else "ブロックされていません"))


@app.get("/api/blocklist")
def api_blocklist():
    from .number_check import mask
    return [{"number": mask(n, show_last=2), "note": note} for n, note in blocklist.load().items()]


# ---------------------------------------------------------------- 画面
def highlight(text: str, phrases: list[str], evidence: list[str] | None = None) -> str:
    """怪しい語句 (キーワード) は赤、学習モデルが反応した文字列は黄色の下線で示す。"""
    if not text:
        return ""
    marks = [0] * len(text)  # 0=なし 1=学習モデル 2=キーワード (キーワード優先)
    for kind, words in ((1, evidence or []), (2, phrases)):
        for w in set(words):
            if len(w.strip()) < (2 if kind == 1 else 1):  # 学習モデルの1文字 (「の」など) は目障りなので出さない
                continue
            for m in re.finditer(re.escape(w), text):
                for i in range(m.start(), m.end()):
                    marks[i] = max(marks[i], kind)
    out, i = [], 0
    while i < len(text):
        j = i
        while j < len(text) and marks[j] == marks[i]:
            j += 1
        seg = html.escape(text[i:j])
        out.append(seg if marks[i] == 0 else (f"<mark>{seg}</mark>" if marks[i] == 2 else f"<u class=ev>{seg}</u>"))
        i = j
    return "".join(out)


PAGE = """<!doctype html><html lang="ja"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>留守電チェッカー</title><style>
body{{font-family:sans-serif;margin:0;padding:16px;background:#f4f4f5;color:#18181b}}
h1{{font-size:20px;margin:0 0 12px}}
.card{{background:#fff;border-radius:10px;padding:14px 16px;margin-bottom:12px;border-left:8px solid #ccc}}
.green{{border-color:#16a34a}}.yellow{{border-color:#eab308}}.red{{border-color:#dc2626}}
.risk{{font-size:28px;font-weight:bold}} .meta{{color:#71717a;font-size:13px}}
.text{{margin:8px 0;line-height:1.7;white-space:pre-wrap}}
mark{{background:#fecaca;color:#b91c1c;font-weight:bold;padding:0 2px;border-radius:3px}}
u.ev{{text-decoration:none;background:#fef3c7;border-bottom:2px solid #d97706}}
.calc{{font-size:13px;color:#3f3f46;margin-top:6px}}
.advice{{background:#eff6ff;border-radius:8px;padding:8px 12px;margin-top:8px;font-size:14px}}
.advice ul{{margin:4px 0 0;padding-left:20px}}
.warn{{background:#fee2e2;color:#991b1b;border-radius:8px;padding:8px 12px;margin-top:8px;font-weight:bold;font-size:14px}}
button{{padding:6px 12px;border-radius:6px;border:1px solid #a1a1aa;background:#fff;cursor:pointer}}
.form{{background:#fff;border-radius:10px;padding:12px 16px;margin-bottom:12px}}
.form input[type=text],.form textarea{{width:100%;box-sizing:border-box;padding:6px;font-size:15px;margin:4px 0 8px}}
.form label{{font-size:13px;color:#52525b}}
</style></head><body><h1>留守電 詐欺チェッカー</h1>
<form class="form" method="post" action="/check" enctype="multipart/form-data" onsubmit="this.querySelector('button').textContent='判定中…'">
<input type="hidden" name="form" value="1">{token_field}
<label>電話番号 (空欄なら非通知扱いで、自動ブロックもされない。試すときは架空の番号 例: +86 10 0000 0000)</label><input type="text" name="number">
<label>留守電の音声ファイル (m4a / mp3 / wav)</label><br><input type="file" name="file" accept="audio/*"><br>
<label>または文字起こし済みの文 (音声を選ばなかったときに使う)</label><textarea name="text" rows="2"></textarea>
<button>判定する</button></form>
{cards}
<script>
// 5秒ごとに結果を更新。ただし入力中・ファイル選択中は更新しない (入れた内容が消えるため)
setInterval(() => {{
  const f = document.querySelector('.form');
  const busy = f.contains(document.activeElement) || [...f.querySelectorAll('input[type=text],textarea')].some(e => e.value)
               || f.querySelector('input[type=file]').files.length;
  if (!busy) location.reload();
}}, 5000);
</script></body></html>"""


@app.get("/", response_class=HTMLResponse)
def index():
    cards = []
    for r in logbook.recent(10):
        reasons = " / ".join(r.get("number_reasons", []) + r.get("content_reasons", []))
        notified = "通知済み" if r.get("notified") else (
            f'<form method="post" action="/notify/{r["id"]}" style="display:inline">'
            f'<button>家族に通知</button></form>')
        if r.get("number") and blocklist.is_blocked(r["number"]):
            notified += (f' <form method="post" action="/unblock/{r["id"]}" style="display:inline">'
                         f'<button>ブロック解除</button></form> <span class=meta>自動ブロック中</span>')
        else:
            # ブロックされていない理由を必ず出す (「動いていない」のか「対象外」なのかが分かるように)
            if not config.AUTO_BLOCK:
                why = "自動ブロックは無効 (.env の AUTO_BLOCK=0)"
            elif r.get("block_skipped"):
                why = r["block_skipped"]
            elif not r.get("number") and r.get("content_score") is not None and r["risk"] >= config.AUTO_BLOCK_THRESHOLD:
                why = "番号が分からないためブロックできませんでした"
            elif r.get("blocked_added"):
                why = "ブロック解除済み"
            elif r.get("content_score") is None:
                why = "番号だけの判定なのでブロックしない"
            elif r["risk"] < config.AUTO_BLOCK_THRESHOLD:
                why = f"危険度が {config.AUTO_BLOCK_THRESHOLD} 未満なのでブロックしない"
            elif r.get("number_kind") == "blacklist":
                why = "危険番号リストに登録済みの番号です"
            elif "block_skipped" not in r and "blocked_added" not in r:
                why = "自動ブロックを入れる前の判定のため対象外"
            else:
                why = "ブロックしていない (外部から解除された可能性)"
            notified += f' <span class=meta>自動ブロック: {html.escape(why)}</span>'
        shown_number = mask(r["number"], show_last=2) if r.get("number") else "なし (非通知・未入力)"
        calc = explain(r.get("number_score", 0), r.get("content_score"), r.get("number_kind") == "blacklist", r["risk"]) \
            if "number_score" in r else ""
        if r.get("evidence"):
            calc = "赤=キーワード / 黄=学習モデルが反応した文字列 ・ " + calc
        meaning = ""
        if is_foreign(r):
            terms = list(dict.fromkeys(r.get("phrases", []) + r.get("evidence", [])))
            terms = [t for t in terms if not any(t != u and t in u for u in terms)]
            glossed = [f"{t} = {gloss(t)}" for t in terms if gloss(t)]
            if glossed:
                meaning = f'<div class="calc">意味: {html.escape(" / ".join(glossed))}</div>'
        adv = r.get("advice") or {}
        adv_html = ""
        if adv.get("callback_warnings"):
            adv_html += "".join(f'<div class="warn">{html.escape(w)}</div>' for w in adv["callback_warnings"])
        if r["level"] != "green" and adv.get("types"):
            items = "".join(f"<li>{html.escape(x)}</li>" for x in adv.get("never", []) + adv.get("actions", [])[:5]
                            + [adv.get("common", "")])
            adv_html += (f'<div class="advice"><b>似ている手口: {html.escape(" / ".join(adv["types"]))}</b>'
                         f'<ul>{items}</ul></div>')
        transcript = highlight(r.get("transcript", ""), r.get("phrases", []), r.get("evidence", [])) or "<span class=meta>(音声なし)</span>"
        cards.append(
            f'<div class="card {r["level"]}"><div class="risk">危険度 {r["risk"]}/9 {LEVEL_JA[r["level"]]}</div>'
            f'<div class="meta">{html.escape(r["time"])} ・ 番号 {html.escape(shown_number)} ・ {html.escape(r["source"])} ・ '
            f'{html.escape(r.get("content_backend", "番号のみ"))} ・ 処理 {r.get("total_sec", "-")}秒</div>'
            f'<div class="text">{transcript}</div><div class="meta">{html.escape(reasons)}</div>'
            f'{meaning}<div class="calc">{html.escape(calc)}</div>{adv_html}'
            f'<div style="margin-top:8px">{notified}</div></div>')
    token_field = '<label>トークン</label><input type="text" name="token">' if config.CHECK_TOKEN else ""
    return PAGE.format(cards="".join(cards) or "<p>まだ結果がありません</p>", token_field=token_field)
