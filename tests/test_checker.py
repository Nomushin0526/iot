"""PC上で動くテスト (GPIOは gpiozero の模擬ピン)。リポジトリ直下で `python -m pytest tests -q`"""
import os

os.environ["USE_HARDWARE"] = "0"
os.environ["CONTENT_BACKEND"] = "keyword"  # テストで外部APIを呼ばない
os.environ["SLACK_WEBHOOK_URL"] = ""

import pytest
from gpiozero import Device

from checker import config, hardware as hw
from checker.content_check import keyword_score, mask_pii
from checker.number_check import check_number, load_blacklist, mask, normalize
from checker.risk import combine, level


@pytest.fixture(autouse=True)
def tmp_data(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "LOG_CSV", tmp_path / "log.csv")
    monkeypatch.setattr(config, "RESULTS_JSONL", tmp_path / "results.jsonl")
    monkeypatch.setattr(config, "UPLOAD_DIR", tmp_path / "uploads")
    monkeypatch.setattr(config, "AUTO_BLOCK_CSV", tmp_path / "auto_blocklist.csv")
    yield
    if Device.pin_factory is not None:
        Device.pin_factory.reset()


# ---------------------------------------------------------------- 表示のビット割り当て
def test_glyph_bits_match_wiring():
    # 1 = b,c → Q7,Q1 / 8 = 全セグ → Q1〜Q7 (Q0 は未使用)
    assert hw.glyph_bits("1") == (1 << 7) | (1 << 1)
    assert hw.glyph_bits("8") == 0b11111110
    assert hw.glyph_bits("-") == 1 << 4  # g = Q4


def test_bar_bits_order():
    assert hw.bar_bits(0) == 0
    assert hw.bar_bits(1) == 1 << 7                     # 1段目 = Q7
    assert hw.bar_bits(2) == (1 << 7) | (1 << 6)
    assert hw.bar_bits(7) == 0b11111110                 # Q7〜Q1
    assert [hw.risk_to_bar(r) for r in (0, 4, 9)] == [0, 3, 7]


def test_shift_register_sends_q7_first():
    hw.use_mock_pins()
    sr = hw.ShiftRegister(**hw.SEG_SR)
    sent = []
    orig_on = sr.sck.on
    sr.sck.on = lambda: (sent.append(int(sr.ser.value)), orig_on())
    sr.write(0b10000001)  # Q7 と Q0
    assert sent == [1, 0, 0, 0, 0, 0, 0, 1]
    assert sr.value == 0b10000001
    sr.close()


def test_panel_show_risk_colors():
    hw.use_mock_pins()
    p = hw.Panel()
    p.show_risk(9)
    assert p.rgb.color == (1, 0, 0) and p.bar.value == hw.bar_bits(7) and p.seg.value == hw.glyph_bits("9")
    p.show_risk(5)
    assert p.rgb.color == hw.COLORS["yellow"]
    p.show_risk(1)
    assert p.rgb.color == (0, 1, 0)
    p.close()


def test_sequential_rgb_never_lights_two_colors_at_once():
    """共通抵抗1本の配線では2色同時点灯で赤しか光らないので、黄色は赤と緑を交互に点ける。"""
    import time
    hw.use_mock_pins()
    rgb = hw.SequentialRGB(**hw.RGB_PINS)
    r, g, b = rgb._leds
    lit, overlaps = [], []
    for name, led in zip("rgb", rgb._leds):  # 点ける瞬間に他の色が消えているかを記録
        def on(led=led, name=name, orig=led.on):
            if any(o.value for o in rgb._leds if o is not led):
                overlaps.append(name)
            lit.append(name)
            orig()
        led.on = on
    rgb.color = hw.COLORS["yellow"]
    time.sleep(0.3)
    rgb.off()
    assert overlaps == []                  # 赤と緑が同時に点いた瞬間がない
    assert "r" in lit and "g" in lit and "b" not in lit  # 赤と緑の両方が点いている
    rgb.color = (0, 1, 0)                  # 1色だけなら点けっぱなし
    assert rgb._thread is None and (r.value, g.value, b.value) == (0, 1, 0)
    rgb.blink(0.05, 0.05, on_color=(0, 0, 1))
    time.sleep(0.2)
    assert rgb._thread is not None
    rgb.off()
    assert (r.value, g.value, b.value) == (0, 0, 0) and rgb._thread is None
    rgb.close()


def test_button_short_press_and_hold():
    import time
    hw.use_mock_pins()
    events = []
    b = hw.NotifyButton(on_press=lambda: events.append("press"), on_hold=lambda: events.append("hold"), hold_time=0.4)
    b.COOLDOWN = 0.2
    pin = Device.pin_factory.pin(hw.NOTIFY_BUTTON)
    pin.drive_low(); time.sleep(0.15); pin.drive_high()   # 短押し (pull_up なので押す=LOW)
    time.sleep(0.3)
    pin.drive_low(); time.sleep(0.7); pin.drive_high()    # 長押し (hold_time より長い)
    time.sleep(0.15)
    assert events == ["press", "hold"]
    b.close()


def _bouncy(pin, hold: float):
    """実機のチャタリングを再現: 押す瞬間と離す瞬間に 1ms 刻みで10回跳ねる。"""
    import time
    for _ in range(10):
        pin.drive_low(); time.sleep(0.001); pin.drive_high(); time.sleep(0.001)
    pin.drive_low(); time.sleep(hold)
    for _ in range(10):
        pin.drive_high(); time.sleep(0.001); pin.drive_low(); time.sleep(0.001)
    pin.drive_high()


def test_button_with_chatter():
    """跳ねながら押しても1回の操作は1回として数え、本物の押下は捨てない。"""
    import time
    hw.use_mock_pins()
    events = []
    b = hw.NotifyButton(on_press=lambda: events.append("press"), on_hold=lambda: events.append("hold"), hold_time=0.6)
    b.COOLDOWN = 0.3
    pin = Device.pin_factory.pin(hw.NOTIFY_BUTTON)
    for _ in range(40):                       # 押していないのに入るノイズ (1ms)
        pin.drive_low(); time.sleep(0.001); pin.drive_high(); time.sleep(0.001)
    time.sleep(0.1)
    assert events == []
    _bouncy(pin, 0.15); time.sleep(0.4)       # 跳ねる短押し → 1回
    _bouncy(pin, 0.15); time.sleep(0.4)       # もう1回 (クールダウン後) → 1回
    assert events == ["press", "press"]
    _bouncy(pin, 0.9); time.sleep(0.2)        # 跳ねる長押し → hold 1回
    assert events == ["press", "press", "hold"]
    b.close()


# ---------------------------------------------------------------- 番号判定
def test_normalize_and_mask():
    assert normalize("＋８１ ９０－１２３４－５６７８") == "09012345678"
    assert normalize("+1 (202) 555-0100") == "+12025550100"
    assert mask("050-1234-5678") == "0501*******"
    assert mask("090-1234-5678", show_last=2) == "090******78"


def test_number_rules(tmp_path):
    bl = tmp_path / "bl.csv"
    bl.write_text("# comment\nnumber,note\n03-1111-2222,テスト\n", encoding="utf-8")
    blacklist = load_blacklist(bl)
    assert check_number("0311112222", blacklist).kind == "blacklist"
    assert check_number("+86 10 1234 5678", {}).kind == "international"
    assert check_number("010-86-1234", {}).kind == "international"
    assert check_number("+81 3 3300 1234", {}).kind == "landline"   # +81 は国内
    assert check_number("050-1234-5678", {}).score == 0.5
    assert check_number("", {}).kind == "hidden"


# ---------------------------------------------------------------- 内容判定
def test_mask_pii_keeps_organizations():
    t = "警視庁の田中と申します。山田様の口座が犯罪に悪用されています。090-1234-5678まで連絡を。"
    m = mask_pii(t)
    assert "田中" not in m and "山田" not in m and "090" not in m
    assert "警視庁" in m and "口座が犯罪に悪用" in m


@pytest.mark.parametrize("text,scam", [
    ("こちら市役所です。医療費の還付金があります。本日中にATMで手続きしてください。", True),
    ("こちらはそうむしょうです お客様の電話は2時間後に停止します 1番を押してください", True),  # ASRノイズあり
    ("もしもし俺だけど、スマホ落としちゃって番号変わったから。誰にも言わないで。", True),
    ("您好，这里是DHL快递。您的包裹涉嫌违禁物品，请按1。", True),
    # whisper base の実際の出力 (還付金→乾吹金, 期限→機嫌 の誤変換あり)
    ("こちらは仕役所の保健燃金化です。医療費の乾吹金が28000円ございます。受け取り機嫌は本日までです。お近くのATMで手続きをお願いします。", True),
    ("こちらは桜四角リニックです。明日午後3時の5夜役の確認のお電話です。変更をご規模の場合は心量時間内にお電話ください。", False),
    ("さくら歯科です。明日午後3時のご予約の確認です。変更は診療時間内にお電話ください。", False),
    ("あ、もしもしお母さんだけど、週末そっちに行くね。また電話するね。", False),
])
def test_keyword_score(text, scam):
    r = keyword_score(text)
    assert (r.score >= 0.5) == scam, (r.score, r.reasons)
    if scam:
        assert r.phrases and all(p in text for p in r.phrases)


def test_risk_combine():
    assert combine(0.1, 0.0) == 0
    assert combine(0.1, 0.95) >= 8        # 内容だけで高リスク
    assert combine(1.0, 0.0, blacklisted=True) == 8
    assert combine(0.8, None) == 7        # 番号のみ: 国際電話
    assert [level(r) for r in (3, 4, 6, 7)] == ["green", "yellow", "yellow", "red"]


# ---------------------------------------------------------------- サーバー (音声なし)
def test_server_number_only_and_page():
    from fastapi.testclient import TestClient
    from checker import server
    with TestClient(server.app) as client:
        r = client.post("/check", data={"number": "+86 10 1234 5678"})
        assert r.status_code == 200, r.text
        body = r.json()
        assert body["risk"] == 7 and "危険度 7/9" in body["message"]
        assert server.HW.panel.seg.value == hw.glyph_bits("7")   # 7セグに反映
        page = client.get("/").text
        assert "危険度 7/9" in page
        assert client.get("/api/results").json()[0]["number_kind"] == "international"


def test_server_token(monkeypatch):
    from fastapi.testclient import TestClient
    from checker import server
    monkeypatch.setattr(config, "CHECK_TOKEN", "secret")
    with TestClient(server.app) as client:
        assert client.post("/check", data={"number": "0312345678"}).status_code == 401
        assert client.post("/check", data={"number": "0312345678", "token": "secret"}).status_code == 200
        assert client.post("/check", data={"number": "0312345678"}, headers={"X-Token": "secret"}).status_code == 200


def test_keypad_flow():
    from fastapi.testclient import TestClient
    from checker import server
    import time
    with TestClient(server.app):
        h = server.HW
        for k in "05012345678":
            h.on_key(k)
        h.on_key("D")
        h.on_key("8")
        assert h.buffer == "05012345678"
        h.on_key("#")
        for _ in range(50):
            if h.last_result:
                break
            time.sleep(0.05)
        assert h.last_result["number_kind"] == "ip_phone" and h.last_result["source"] == "keypad"
        h.on_key("*")
        assert h.buffer == ""


def test_matches_hw_test_wiring():
    """部品テスト用の hw_test.py と本体のピン・割り当てが食い違っていないか (配線変更時の取り違え防止)。"""
    import hw_test as t
    assert (t.SEG_SER, t.SEG_RCK, t.SEG_SCK) == tuple(hw.SEG_SR.values())
    assert (t.BAR_SER, t.BAR_RCK, t.BAR_SCK) == tuple(hw.BAR_SR.values())
    assert (t.RGB_R, t.RGB_G, t.RGB_B) == tuple(hw.RGB_PINS.values())
    assert t.BUTTON_PIN == hw.NOTIFY_BUTTON
    assert tuple(t.KEY_ROWS) == hw.KEYPAD_ROWS and tuple(t.KEY_COLS) == hw.KEYPAD_COLS
    assert tuple(map(tuple, t.KEYS)) == hw.KEYPAD_KEYS
    assert t.SEG_TO_Q == hw.SEG_TO_Q
    assert {str(k): v for k, v in t.DIGIT_SEGS.items()} == {k: hw.GLYPHS[k] for k in "0123456789"}
    assert tuple(t.BAR_ORDER_Q) == hw.BAR_ORDER_Q
    assert [round(r * 7 / 9) for r in range(10)] == [hw.risk_to_bar(r) for r in range(10)]


def test_dotenv_strips_inline_comments(tmp_path, monkeypatch):
    """.env.example の「KEY=値   # 説明」形式を正しく読めるか (以前はコメントまで値に入っていた)。"""
    from checker.config import _load_dotenv
    for k in ("WHISPER_MODEL", "USE_HARDWARE", "Q1", "Q2", "URL"):
        monkeypatch.delenv(k, raising=False)
    env = tmp_path / ".env"
    env.write_text(
        "WHISPER_MODEL=small              # tiny / base / small\n"
        "USE_HARDWARE=1                   # 0 で GPIO を使わない\n"
        'Q1="a # not comment"   # comment\n'
        "Q2='x'\n"
        "URL=https://hooks.slack.com/services/T0/B0/abc#frag\n", encoding="utf-8")
    _load_dotenv(env)
    assert os.environ["WHISPER_MODEL"] == "small"
    assert os.environ["USE_HARDWARE"] == "1"
    assert os.environ["Q1"] == "a # not comment"
    assert os.environ["Q2"] == "x"
    assert os.environ["URL"].endswith("abc#frag")   # 空白なしの # は値の一部


def test_env_example_parses_cleanly(monkeypatch):
    """.env.example をそのままコピーした .env で、ハードウェア有効・Whisper small になること。"""
    from checker.config import ROOT, _load_dotenv, env_bool
    for k in ("WHISPER_MODEL", "USE_HARDWARE", "NOTIFY_THRESHOLD", "PORT", "KEEP_AUDIO"):
        monkeypatch.delenv(k, raising=False)
    _load_dotenv(ROOT / ".env.example")
    assert os.environ["WHISPER_MODEL"] == "small"
    assert env_bool("USE_HARDWARE") is True
    assert os.environ["NOTIFY_THRESHOLD"] == "7" and os.environ["PORT"] == "8000"


def test_find_busy_pins_reports_pin_in_use():
    hw.use_mock_pins()
    from gpiozero import DigitalOutputDevice
    d = DigitalOutputDevice(8)  # バーグラフ用 RCK を先に使用中にしておく
    busy = hw.find_busy_pins()
    assert any(b.startswith("GPIO8 ") and "SPI" in b for b in busy)
    assert len(busy) == 1
    d.close()


def test_classifier_backend(tmp_path, monkeypatch):
    """学習済み分類器バックエンド: 小さなデータで学習したモデルを読み込んで判定できること。"""
    import joblib
    from sklearn.feature_extraction.text import TfidfVectorizer
    from sklearn.linear_model import LogisticRegression
    from sklearn.pipeline import Pipeline
    from checker import classifier
    from checker.content_check import check_content
    texts = ["還付金があります ATMで手続きを", "未納料金 2時間後に停止 1番を押して", "口座が犯罪に悪用 至急連絡",
             "明日のご予約の確認です", "お荷物の不在連絡です 再配達は", "週末そっちに行くね また電話するね"]
    pipe = Pipeline([("tfidf", TfidfVectorizer(analyzer="char_wb", ngram_range=(1, 3))),
                     ("clf", LogisticRegression())]).fit(texts, [1, 1, 1, 0, 0, 0])
    path = tmp_path / "m.joblib"
    joblib.dump({"pipeline": pipe, "trained_at": "test", "n_train": 6}, path)
    monkeypatch.setattr(config, "CLASSIFIER_MODEL", path)
    monkeypatch.setattr(classifier, "_model", None)
    scam = check_content("市役所です 還付金があるのでATMへ", "classifier")
    safe = check_content("歯科です 明日のご予約の確認です", "classifier")
    assert scam.backend == "classifier" and scam.score > safe.score
    assert "ATM" in scam.phrases                       # ハイライト用の語句はキーワード判定から
    assert any("学習モデル" in r for r in scam.reasons) == (scam.score >= 0.5)
    assert not any("学習モデル" in r for r in safe.reasons) or safe.score >= 0.5
    monkeypatch.setattr(config, "CLASSIFIER_MODEL", tmp_path / "missing.joblib")
    monkeypatch.setattr(classifier, "_model", None)
    fb = check_content("還付金 ATM", "classifier")       # モデルが無ければキーワード判定にフォールバック
    assert fb.backend == "keyword" and "classifier failed" in fb.error


def test_server_text_only():
    """音声なしで text を送ると内容判定まで行う (分類器・キーワードの動作確認用)。"""
    from fastapi.testclient import TestClient
    from checker import server
    with TestClient(server.app) as client:
        body = client.post("/check", data={"number": "03-1234-5678",
                                           "text": "市役所です。医療費の還付金があります。本日中にATMで手続きしてください。"}).json()
        assert body["content_score"] >= 0.5 and body["risk"] >= 5 and "ATM" in body["phrases"]
        assert body["blocked_added"] == (body["risk"] >= 7)  # 危険なら番号を自動ブロック
        safe = client.post("/check", data={"number": "03-9876-5432",
                                           "text": "さくら歯科です。明日午後3時のご予約の確認です。"}).json()
        assert safe["risk"] <= 3


def test_slack_bot_token_and_webhook(monkeypatch):
    """Webhook 優先、無ければ Bot トークン + チャンネルで chat.postMessage。API エラーは原因を日本語で返す。"""
    import io, json as _json
    from checker import notify
    sent = []

    class Resp(io.BytesIO):
        status = 200
        def __enter__(self): return self
        def __exit__(self, *a): pass

    def fake_urlopen(req, timeout):
        sent.append((req.full_url, dict(req.header_items()), _json.loads(req.data)))
        if "chat.postMessage" in req.full_url:
            ok = req.get_header("Authorization") == "Bearer xoxb-good"
            return Resp(_json.dumps({"ok": ok, **({} if ok else {"error": "not_in_channel"})}).encode())
        return Resp(b"ok")

    monkeypatch.setattr(notify.urllib.request, "urlopen", fake_urlopen)
    monkeypatch.setattr(config, "SLACK_WEBHOOK_URL", "")
    monkeypatch.setattr(config, "SLACK_BOT_TOKEN", "")
    monkeypatch.setattr(config, "SLACK_CHANNEL", "")
    assert notify.send_slack("x")[0] is False and not sent            # 設定なし

    monkeypatch.setattr(config, "SLACK_BOT_TOKEN", "xoxb-good")
    monkeypatch.setattr(config, "SLACK_CHANNEL", "C123")
    ok, info = notify.send_slack("テスト")
    assert ok and sent[-1][2] == {"channel": "C123", "text": "テスト"}

    monkeypatch.setattr(config, "SLACK_BOT_TOKEN", "xoxb-bad")
    ok, info = notify.send_slack("テスト")
    assert not ok and "not_in_channel" in info and "/invite" in info

    monkeypatch.setattr(config, "SLACK_WEBHOOK_URL", "https://hooks.slack.com/services/T/B/x")
    ok, info = notify.send_slack("テスト")
    assert ok and sent[-1][0].startswith("https://hooks.slack.com") and "Authorization" not in sent[-1][1]


def test_traditional_chinese_normalized():
    """Whisper が繁体字で書き起こしても、簡体字のパターンで拾えること (実際の入管かたりの留守電で起きた)。"""
    from checker.textnorm import to_simplified
    assert to_simplified("請按一 出入國管理局") == "请按一 出入国管理局"
    r = keyword_score("出入國管理局通知，您的護照涉嫌洗錢，請按一")
    assert "大使館・入管・国際宅配" in r.reasons and "中国語の詐欺定型句" in r.reasons
    assert all(p in "出入國管理局通知，您的護照涉嫌洗錢，請按一" for p in r.phrases)  # ハイライトは元の文の語句


# ---------------------------------------------------------------- 発信国・通知の内訳
def test_country_of_international_numbers():
    from checker.countries import country_of
    assert country_of("+12025550100") == ("1", "アメリカ・カナダ")
    assert country_of("+18765550101") == ("1-876", "ジャマイカ")   # +1 のカリブ海の国はエリアコードで見分ける
    assert country_of("+85212345678") == ("852", "香港")            # 長い国番号を優先 (+85 ではない)
    assert country_of("01044207946000") == ("44", "イギリス")       # 010 発信も読む
    assert country_of("+999123") is None
    assert country_of("09012345678") is None


def test_number_check_reports_country():
    from checker.number_check import check_number
    r = check_number("+86 10 1234 5678", {})
    assert r.kind == "international" and r.country == "中国" and r.country_code == "86"
    assert "中国" in r.reasons[0]
    assert check_number("09012345678", {}).country == ""


def test_slack_message_shows_breakdown_and_country():
    from checker import notify
    result = {"risk": 8, "level": "red", "number": "+18765550101", "number_score": 0.8,
              "number_reasons": ["国際電話 (ジャマイカ +1-876)"], "number_kind": "international",
              "number_country": "ジャマイカ", "number_country_code": "1-876",
              "content_score": 0.91, "content_backend": "classifier",
              "content_reasons": ["学習モデルが反応した文字列: 「番を押」", "番号を押す指示"],
              "evidence": ["を押", "番を押"], "phrases": ["1番を押して"],
              "transcript": "在留資格に問題があります。1番を押してください"}
    msg = notify.build_message(result)
    assert "発信国: *ジャマイカ*" in msg
    assert "判定の内訳" in msg and "番号 0.80点" in msg and "内容 0.91点（学習モデル）" in msg
    assert "「番を押」" in msg and "「を押」" not in msg      # 短い方の重複は出さない
    assert "計算: 内容 0.91×0.75" in msg and "危険度 8" in msg
    assert "+18765550101" not in msg                         # 番号は伏せる
    assert "在留資格" not in msg                             # 既定では文の抜粋は送らない


def test_slack_excerpt_is_opt_in(monkeypatch):
    from checker import config, notify
    monkeypatch.setattr(config, "SLACK_SHOW_EXCERPT", True)
    result = {"risk": 3, "level": "green", "number": "", "number_score": 0.5, "number_reasons": [],
              "content_score": 0.2, "content_backend": "keyword", "content_reasons": [],
              "phrases": ["ATM"], "transcript": "明日ATMでお金をおろしてきます"}
    assert "*ATM*" in notify.build_message(result)


def test_risk_explain_number_only_and_blacklist():
    from checker.risk import explain
    assert explain(0.8, None, False, 7) == "番号のみで判定: 0.80 × 9 = 7.2 → 危険度 7"
    assert "最低 8" in explain(1.0, None, True, 9)


# ---------------------------------------------------------------- 自動ブロック
SCAM_TEXT = "こちらは出入国管理局です。在留資格に問題があります。還付金の手続きのため1番を押してください"


def test_auto_block_after_dangerous_voicemail():
    from checker import blocklist, notify
    from checker.pipeline import run_check
    r = run_check(number="+18765550101", text=SCAM_TEXT, auto_notify=False, save=False, content_backend="keyword")
    assert r["risk"] >= 7 and r["blocked_added"] is True
    assert blocklist.is_blocked("+1 876 555 0101")
    assert "自動ブロックリストに入れました" in notify.build_message(r)
    # 次に同じ番号から来たら、内容が普通でも最初から危険 (最低 8)
    r2 = run_check(number="+18765550101", text="こんにちは、また電話します", auto_notify=False, save=False,
                   content_backend="keyword")
    assert r2["number_kind"] == "blacklist" and r2["risk"] >= 8 and r2["blocked_added"] is False
    assert any("自動ブロック" in x for x in r2["number_reasons"])
    # 誤検知として外すと元に戻る
    assert blocklist.remove("+18765550101") is True
    assert blocklist.remove("+18765550101") is False
    assert not blocklist.is_blocked("+18765550101")


def test_auto_block_skips_number_only_and_manual_list():
    from checker import blocklist
    from checker.pipeline import run_check
    r = run_check(number="+8610123456", auto_notify=False, save=False)  # 番号だけで 7 → 入れない
    assert r["risk"] == 7 and r["blocked_added"] is False
    assert blocklist.load() == {}
    assert blocklist.remove("05000000000") is False  # 手動リスト (blacklist.csv) の番号は外せない


def test_auto_block_can_be_disabled(monkeypatch):
    from checker.pipeline import run_check
    monkeypatch.setattr(config, "AUTO_BLOCK", False)
    r = run_check(number="+18765550101", text=SCAM_TEXT, auto_notify=False, save=False, content_backend="keyword")
    assert r["risk"] >= 7 and r["blocked_added"] is False


def test_keypad_unblock_last_number():
    from fastapi.testclient import TestClient
    from checker import blocklist, server
    import time
    blocklist.add("+18765550101", 9)
    with TestClient(server.app) as client:
        h = server.HW
        h.last_result = {"number": "+18765550101", "risk": 9}
        h.on_key("C")
        assert h.unblock_mode
        h.on_key("#")  # 番号を打たずに # → 直前の結果の番号を解除
        for _ in range(50):
            if not blocklist.is_blocked("+18765550101"):
                break
            time.sleep(0.05)
        assert not blocklist.is_blocked("+18765550101") and not h.unblock_mode
        # 番号を打って解除
        blocklist.add("05012345678", 8)
        for k in "C05012345678#":
            h.on_key(k)
        for _ in range(50):
            if not blocklist.is_blocked("05012345678"):
                break
            time.sleep(0.05)
        assert not blocklist.is_blocked("05012345678")
        assert client.get("/api/blocklist").json() == []
        time.sleep(0.3)  # 解除後の表示更新 (別スレッド) を待ってからピンを閉じる


# ---------------------------------------------------------------- 総務省の番号指定状況
def test_carrier_from_mic_allocation():
    from checker.number_check import carrier_of
    r = check_number("03-3300-1234", {})
    assert r.kind == "landline" and r.carrier == "東日本電信電話株式会社"
    assert "割り当て先: 東日本電信電話株式会社" in r.reasons
    assert carrier_of("06-6201-0000".replace("-", "")) == "西日本電信電話株式会社"
    assert check_number("0120-444-444", {}).carrier  # フリーダイヤルも引ける


def test_unassigned_number_is_suspicious():
    r = check_number("06-6234-0000", {})      # 総務省の表で「未使用」の番号帯
    assert r.kind == "unassigned" and r.score == 0.6 and r.carrier == ""
    assert any("割り当てていない" in x for x in r.reasons)
    assert check_number("+12025550100", {}).kind == "international"  # 国際電話は照合しない
    assert check_number("0312", {}).kind == "invalid"                # 桁数がおかしい番号は桁数の指摘だけ


def test_page_highlight_evidence():
    from checker.server import highlight
    out = highlight("還付金を<受け取る>には1番を押して", ["還付金"], ["番を押", "を押"])
    assert "<mark>還付金</mark>" in out
    assert '<u class=ev>番を押</u>' in out
    assert "&lt;受け取る&gt;" in out  # HTML はエスケープされる
    assert highlight("", ["x"]) == ""


def test_gloss_chinese_evidence():
    from checker.gloss import gloss, is_foreign
    from checker import notify
    assert gloss("请按") == "押してください"
    assert gloss("按一") == "1を押す"
    assert gloss("您的") == "あなたの"
    assert gloss("您的账户") == "あなたの・口座"
    assert gloss("還付金を") is None  # 日本語には付けない
    r = {"risk": 7, "level": "red", "number": "", "number_score": 0.5, "number_reasons": ["番号が不明"],
         "number_kind": "unknown", "content_score": 0.75, "content_backend": "classifier",
         "content_reasons": ["中国語の詐欺定型句"], "evidence": ["请按", "人员"], "phrases": ["按一"],
         "language": "zh", "transcript": "您好，这里是移民局。请按一转人工服务人员。"}
    assert is_foreign(r)
    msg = notify.build_message(r)
    assert "「请按」(押してください)" in msg and "「按一」(1を押す)" in msg and "「人员」(職員・担当者)" in msg
    r_ja = dict(r, language="ja", evidence=["重要"], phrases=["キャッシュカード"])
    assert "(重要な)" not in notify.build_message(r_ja)


def test_advice_types_and_callback():
    from checker import advice
    t = [x.key for x in advice.detect_types("母さん、俺だけど。携帯落として番号変わったんだ。会社のお金のことで困ってて、誰にも言わないで")]
    assert t == ["family"]
    t = [x.key for x in advice.detect_types("警察署の者です。あなたの口座が犯罪に使われています。キャッシュカードを預かりに伺います")]
    assert t == ["police"]
    assert [x.key for x in advice.detect_types("您好，这里是中国大使馆，请按一")] == ["intl"]
    assert advice.detect_types("明日の予約の確認です。よろしくお願いします") == []

    cbs = advice.callback_numbers("市役所です。還付金があります。050-1234-5678 までお電話ください", "0312345678")
    assert cbs and cbs[0]["kind"] == "ip_phone" and not cbs[0]["same_as_caller"]
    assert advice.callback_numbers("お電話ください 03-1234-5678", "03-1234-5678")[0]["same_as_caller"]
    assert advice.callback_numbers("会員番号は 1234567890 です", "") == []  # 折り返しの言葉がなければ拾わない

    assert not advice.build({"transcript": "病院です。予約の件で 03-3300-1234 までお電話ください", "level": "green"})["callback_warnings"]
    adv = advice.build({"transcript": "市役所です。還付金があります。050-1234-5678 までお電話ください", "level": "red",
                        "number": "0312345678", "number_kind": "landline"})
    assert adv["types"] == ["還付金詐欺"]
    assert adv["callback_warnings"] and "78" in adv["callback_warnings"][0] and "1234" not in adv["callback_warnings"][0]
    # 番号だけの国際電話でも国際電話の助言が出る
    assert advice.build({"number_kind": "international"})["types"] == ["国際電話・自動音声 (大使館・入管・宅配をかたる)"]


def test_slack_includes_advice():
    from checker import advice, notify
    r = {"risk": 8, "level": "red", "number": "0312345678", "number_score": 0.1, "number_reasons": ["固定電話"],
         "number_kind": "landline", "content_score": 0.9, "content_backend": "keyword",
         "content_reasons": ["還付金・払い戻し"], "phrases": ["還付金"],
         "transcript": "市役所です。還付金があります。ATMで手続きを。050-1234-5678 までお電話ください"}
    r["advice"] = advice.build(r)
    msg = notify.build_message(r)
    assert "似ている手口:* 還付金詐欺" in msg and "ATM に行かない" in msg and "別の番号" in msg
    g = dict(r, level="green", risk=1)
    g["advice"] = advice.build({"transcript": "明日の予約の確認です"})
    assert "似ている手口" not in notify.build_message(g)


def test_auto_block_skipped_reason_without_number():
    from checker.pipeline import run_check
    from checker import notify
    r = run_check(number="", text="警察です。あなたの口座が犯罪に使われています。キャッシュカードと暗証番号を確認します。ATMへ",
                  source="test", content_backend="keyword", auto_notify=False, save=False)
    assert r["risk"] >= 7 and not r["blocked_added"]
    assert r["block_skipped"] == "番号が分からないためブロックできませんでした"
    assert "自動ブロック: 番号が分からない" in notify.build_message(r)


def test_browser_form_check_and_block():
    """結果画面の入力欄から送る (ターミナル不要)。送ったら結果画面に戻り、危険なら番号がブロックされる。"""
    from fastapi.testclient import TestClient
    from checker import server, blocklist
    with TestClient(server.app) as client:
        page = client.get("/").text
        assert 'action="/check"' in page and 'name="form" value="1"' in page
        res = client.post("/check", data={"form": "1", "number": "+86 10 0000 0000",
                                          "text": "警察です。あなたの口座が犯罪に使われています。キャッシュカードと暗証番号が必要です。ATMへ"})
        assert res.status_code == 200 and 'url=/' in res.text
        assert blocklist.is_blocked("+861000000000")
        assert "ブロック解除" in client.get("/").text


def test_page_explains_block_for_old_records():
    """理由の項目がない古い記録でも、番号なしなら「番号が分からない」と出す。"""
    from fastapi.testclient import TestClient
    from checker import server, logbook
    logbook.append({"id": "old1", "time": "2026-12-01T10:00:00", "source": "iphone", "number": "", "risk": 8,
                    "level": "red", "content_score": 0.9, "number_score": 0.5, "number_kind": "hidden",
                    "transcript": "警察です", "notified": True})
    with TestClient(server.app) as client:
        assert "自動ブロック: 番号が分からないためブロックできませんでした" in client.get("/").text
