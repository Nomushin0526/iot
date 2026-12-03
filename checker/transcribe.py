"""faster-whisper による文字起こし (Pi の中で実行。音声は外部に出さない)。"""
import re
import threading
import time
from dataclasses import dataclass

from . import config

# 無音区間などで Whisper が出しがちな定番の幻覚フレーズ (判定を狂わせるので除く)
HALLUCINATIONS = [
    "ご視聴ありがとうございました", "チャンネル登録よろしくお願いします", "字幕由Amara.org社区提供",
    "请不吝点赞 订阅 转发 打赏支持明镜与点点栏目", "Thank you for watching", "Thanks for watching",
]


@dataclass
class Transcript:
    text: str
    language: str
    language_prob: float
    audio_sec: float
    elapsed_sec: float   # 文字起こしにかかった時間 (Pi 5 での計測用)
    model: str


_model = None
_model_lock = threading.Lock()


def get_model():
    """初回だけモデルを読み込む (Pi 5 で small は数秒〜十数秒)。"""
    global _model
    with _model_lock:
        if _model is None:
            from faster_whisper import WhisperModel
            t = time.time()
            _model = WhisperModel(config.WHISPER_MODEL, device="cpu", compute_type="int8")
            print(f"[whisper] loaded '{config.WHISPER_MODEL}' in {time.time() - t:.1f}s")
        return _model


def clean(text: str) -> str:
    for h in HALLUCINATIONS:
        text = text.replace(h, "")
    return re.sub(r"\s+", " ", text).strip()


# VAD (無音を飛ばす) は幻覚を減らすが、機械的な合成音声の自動音声では話し声まで捨てることがある
# (実際の警察公開音声で 14.7秒 → 2文だけになった)。1秒あたりこの文字数を下回ったら VAD なしでやり直す
MIN_CHARS_PER_SEC = 2.0


def _run(model, path: str, vad: bool):
    segments, info = model.transcribe(
        path,
        language=config.WHISPER_LANGUAGE or None,  # None で自動判定 (国際電話の英語・中国語に対応)
        beam_size=1,          # Pi では速度優先
        vad_filter=vad,       # 無音を飛ばして幻覚を減らす
        condition_on_previous_text=False,
    )
    return clean("".join(s.text for s in segments)), info  # ジェネレーターなのでここで実際に処理が走る


def transcribe(path: str) -> Transcript:
    model = get_model()
    t = time.time()
    text, info = _run(model, path, vad=True)
    if info.duration >= 5 and len(text) < info.duration * MIN_CHARS_PER_SEC:
        retry, retry_info = _run(model, path, vad=False)
        print(f"[whisper] 文字起こしが短すぎる ({len(text)}文字/{info.duration:.0f}秒) → VADなしで再実行: {len(retry)}文字")
        if len(retry) > len(text):
            text, info = retry, retry_info
    return Transcript(
        text=text,
        language=info.language,
        language_prob=round(info.language_probability, 3),
        audio_sec=round(info.duration, 1),
        elapsed_sec=round(time.time() - t, 1),
        model=config.WHISPER_MODEL,
    )
