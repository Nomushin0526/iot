# 最終制作日の手順（コマンドをこの順に実行）

コマンドはラズパイの**ターミナル**で実行する（`Ctrl+Alt+T` で開く。貼り付けは `Ctrl+Shift+V`）。
Thonny で動かすものは「Thonny で」と書いてある。困ったら一番下の「困ったとき」を見る。

---

## 0. 準備（5分）: コードと学習モデルを最新にする

```bash
cd ~/iot && git pull
```

学習データ（`scam_voicemail/data/` の `train.jsonl` など）は Git に入っているので、消さないこと。
もし消してしまったら、次で元に戻せる:

```bash
cd ~/iot && git checkout -- scam_voicemail/data
```

ライブラリを足して、学習モデルを作り直す（数秒）:

```bash
~/iot-venv/bin/pip install opencc-python-reimplemented
```

```bash
cd ~/iot/scam_voicemail/scripts && ~/iot-venv/bin/python 05_train_classifier.py
```

最後に `saved -> /home/fu25095/iot/models/scam_clf.joblib` と出て、val の正解率が 98〜99% なら OK。

## 1. 評価用の音声を置く（5分）

読み上げソフトの4件（normal_clinic / normal_delivery / normal_mother / normal_friend）は `git pull` で `~/iot/data/eval_audio/` に入っている。
残りの6件を USB メモリなどから `~/iot/data/eval_audio/` にコピーし、**この名前に変える**:

| 中身 | ファイル名 |
|---|---|
| ドコモかたり | `scam_docomo.m4a` |
| 入管かたり 1件目 | `scam_immigration1.m4a` |
| 入管かたり 2件目 | `scam_immigration2.m4a` |
| 警察: 携帯電話が利用停止（619804.mp3） | `scam_police_stop.mp3` |
| 警察: クレジットカード未納（624469.mp3） | `scam_police2.mp3` |
| アイシティ | `normal_shop.m4a` |

6件を USB メモリなどからラズパイの**ダウンロード**フォルダ（`~/Downloads`。日本語設定だと `~/ダウンロード` のこともある）に元の名前のままコピーしたら、
次のコマンドで名前を付け直しながら移せる（1行ずつ実行）:

```bash
mkdir -p ~/iot/data/eval_audio
```

```bash
mv ~/Downloads/voicemail-C21B5A08*.m4a ~/iot/data/eval_audio/scam_docomo.m4a
```

```bash
mv ~/Downloads/voicemail-29F21036*.m4a ~/iot/data/eval_audio/scam_immigration1.m4a
```

```bash
mv ~/Downloads/voicemail-1AA02332*.m4a ~/iot/data/eval_audio/scam_immigration2.m4a
```

```bash
mv ~/Downloads/voicemail-D5A37837*.m4a ~/iot/data/eval_audio/normal_shop.m4a
```

```bash
mv ~/Downloads/619804.mp3 ~/iot/data/eval_audio/scam_police_stop.mp3
```

```bash
mv ~/Downloads/624469.mp3 ~/iot/data/eval_audio/scam_police2.mp3
```

`そのようなファイルやディレクトリはありません` と出たら、ファイルの場所を探す:

```bash
find ~ -iname "*voicemail*" -o -iname "619804*" -o -iname "624469*" 2>/dev/null
```

確認（10件並べば OK）:

```bash
ls ~/iot/data/eval_audio/
```

## 2. 配線の確認（10分）

```bash
cd ~/iot && python3 diag_display.py
```

7セグ → バーグラフ → 黄色の順に質問が出るので、見え方を入力する。全部期待どおりなら次へ。
（黄色が赤と緑に分かれて見えるのは LED が透明なため。白いテープを貼ると混ざる）

## 3. 評価（15分）: クラウドで出した結果と同じになるか

**Thonny で** `~/iot/run_eval.py` を開いて「実行」（`run_server.py` は動かさない）。

- 初回は10件の文字起こしをするので数分かかる。1件ごとに「○秒の音声 → ○秒」が出る → **Pi 5 での処理時間**としてメモ
- 最後の比較表が `docs/EVAL_RESULTS.md` と同じ（学習モデル 100%、キーワード 50%）なら、Pi でも同じ結果を確認できた
- 違ったら、その比較表をそのまま Claude に貼る

Gemma も Pi で測りたいとき（時間に余裕があれば。1件数十秒〜数分）:

```bash
cd ~/iot && ~/iot-venv/bin/python run_eval.py --with-ollama
```

## 4. 通し動作の確認（15分）

**Thonny で** `~/iot/run_server.py` を開いて「実行」。シェルに `[hw] ready (GPIO)` と出て7セグが「-」になるのを待つ。

キーパッドで試す（`A` は「+」）:

| 入力 | 期待 |
|---|---|
| `A8612345678#`（国際電話） | 7セグ「7」・バー5段・赤・Slack に通知 |
| `05012345678#`（050） | 7セグ「4」・バー3段・黄 |
| `09012345678#`（携帯） | 7セグ「1」・バー1段・緑 |

音声で試す（**別のターミナル**で。Thonny は run_server.py を動かしたまま）:

```bash
cd ~/iot && ~/iot-venv/bin/python demo.py
```

一覧から番号を選んで Enter → LED が青く点滅（文字起こし中）→ 結果の色。
ブラウザで `http://localhost:8000/` を開くと、文字起こしと赤い根拠の語句が見える。`q` で終了。

## 5. デモ動画を撮る（15分）

発表で実演がうまくいかなかったとき用。スマホで次を撮る:

1. キーパッドで国際電話を入力 → 赤・7セグ「7」→ Slack に届いた通知
2. `demo.py` で詐欺の留守電（scam_police2 など）→ 青く点滅 → 赤
3. `demo.py` で正常の留守電（normal_clinic など）→ 緑
4. ブラウザの結果画面（根拠の語句が赤い）

音声は再生されないので教室で撮っても大丈夫。本人の留守電を選ぶときは、ブラウザ画面に名前が映らないものにする（normal_shop は名字が出る）。

## 6. 終わり方

Thonny のシェルで `Ctrl+C`（表示が消えて `[hw] cleared`）→ 赤い停止ボタン。
表示が残ってしまったら:

```bash
cd ~/iot && python3 hw_test.py off
```

## 7. 時間が余ったら: ボタン

`run_server.py` を止めてから、**Thonny で** `~/iot/button_test.py` を開いて「実行」。最初の10秒は触らず、そのあと3回押す。
最後の「===== 結果 =====」を Claude に貼る。

---

## 困ったとき

| 症状 | 対処 |
|---|---|
| `GPIO busy` | 別のプログラムが動いている。Thonny のシェルで `Ctrl+C`、ターミナルの `demo.py` 以外を `Ctrl+C` で止める |
| `ModuleNotFoundError: No module named 'opencc'` | 0. の `pip install opencc-python-reimplemented` をやる |
| `[classifier] ... failed` / キーワード判定になる | 0. の `05_train_classifier.py` をやる |
| `詐欺チェッカーが動いていません`（demo.py） | 先に Thonny で `run_server.py` を実行する |
| `名前が scam / normal で始まらないので使わないファイル` | 1. の表どおりに名前を直す |
| `音声ファイルがありません: ...` | `data/eval_set.csv` に書いてあるのにファイルが無い。`run_eval.py` をもう一度実行すれば一覧を作り直す |
| Slack に届かない | `cd ~/iot && ~/iot-venv/bin/python -m checker.notify` でテスト送信。ネットが無ければ iPhone のテザリングにつなぐ |
| 7セグなどが変な光り方のまま | `python3 hw_test.py off`。それでもだめなら `python3 diag_display.py` で1つずつ確認 |
