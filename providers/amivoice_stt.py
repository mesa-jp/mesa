"""AmiVoice Cloud Platform 同期 HTTP（ログ保存なし）STT プロバイダー。

【セキュリティ・ZDR 設計（Fail-Closed）】
1. 送信先 URL は必ずログ保存なし同期 HTTP エンドポイント
   `https://acp-api.amivoice.com/v1/nolog/recognize` に強制固定する。
   （SLA 2.11 により音声データ・認識結果ログ・profileWords ともにサーバー非保存）
2. API キーは `Authorization: Bearer <token>` ヘッダーで送信し、
   クエリ文字列やマルチパート本文（`u=`）には含めない。
3. 既存 MeSA ローカル辞書 JSON（`canonical` / `readings`）は送信時のみ
   `profileWords` 形式（値のみ URL エンコード・クォートなし）へ自動変換して添付する。
   マイページ登録辞書（`profileId`）との同時指定は公式非推奨のため排他制御とする。
4. 新規外部依存ゼロ（MeSA 同梱の `httpx` のみ使用）。
"""

from __future__ import annotations

import io
import logging
import math
import re
import time
import urllib.parse
import uuid
import wave
from typing import Any, Optional

import httpx

from app_logger import PrivacySanitizingFilter
from providers.base import (
    ProgressCallback,
    ProviderApiError,
    SttProvider,
    SttResult,
    UtteranceSegment,
)

AMIVOICE_NOLOG_URL = "https://acp-api.amivoice.com/v1/nolog/recognize"
AMIVOICE_ALLOWED_URL_PREFIX = "https://acp-api.amivoice.com/v1/nolog/"
DEFAULT_AMIVOICE_ENGINE = "-a-medical"
DEFAULT_AMIVOICE_TIMEOUT_SEC = 300.0
DEFAULT_MAX_PROFILE_WORDS_ENCODED_BYTES = 16 * 1024  # 16 KiB 安全上限

# 発話セグメント適応分割のしきい値（Step 2B: 話者分離 ON/OFF 両対応）
SEGMENT_SILENCE_GAP_MS = 1200       # 無音ポーズ >= 1.2秒で新セグメント
SEGMENT_SOFT_MAX_DURATION_MS = 15000  # 15秒以上かつ句点到達で分割
SEGMENT_HARD_MAX_DURATION_MS = 20000  # 句点なし長発話は 20秒で強制細分化
SEGMENT_SOFT_MAX_CHARS = 80         # 80文字以上かつ句点到達で分割
SEGMENT_HARD_MAX_CHARS = 120        # 句点なし長発話は 120文字で強制細分化
_SENTENCE_END_CHARS = ("。", "！", "？", "!", "?")

_RE_ENGINE_NAME = re.compile(r"^[A-Za-z0-9_-]{2,64}$")
_RE_SANITIZE_WORD = re.compile(r"[\r\n\t|]+")
_RE_WHITESPACE = re.compile(r"\s+")
_RE_MIME_TYPE = re.compile(r"^[A-Za-z0-9!#$&^_.+-]+/[A-Za-z0-9!#$&^_.+-]+$")

_logger = logging.getLogger(__name__)


def convert_dictionary_to_profile_words(
    dictionary_data: Optional[dict[str, Any]],
    *,
    max_encoded_bytes: int = DEFAULT_MAX_PROFILE_WORDS_ENCODED_BYTES,
) -> tuple[str, int]:
    """MeSA の既存ローカル辞書 JSON を AmiVoice `profileWords` 文字列へ変換する。

    入力例:
      {
        "enabled": true,
        "terms": [
          {"canonical": "第一病院", "readings": ["だいいちびょういん"], "category": "病院名"},
          {"canonical": "レルベア", "readings": ["れるべあ"]}
        ]
      }

    戻り値:
      (url_encoded_profile_words_value, registered_pair_count)
      ※辞書無効・空の場合は ("", 0)。
      ※AmiVoice 仕様により、値全体のみを URL エンコードし、外側にクォートは付けない。
    """
    if not isinstance(dictionary_data, dict):
        return "", 0
    if not dictionary_data.get("enabled", False):
        return "", 0

    terms = dictionary_data.get("terms")
    if not isinstance(terms, list) or not terms:
        return "", 0

    pairs: list[str] = []
    seen: set[str] = set()

    for entry in terms:
        if not isinstance(entry, dict):
            continue
        raw_written = str(entry.get("canonical") or "").strip()
        if not raw_written:
            continue
        # パイプ・改行・空白は profileWords 区切り構文を壊すため除去・正規化
        written = _RE_WHITESPACE.sub("", _RE_SANITIZE_WORD.sub("", raw_written))
        if not written:
            continue

        readings = entry.get("readings")
        if not isinstance(readings, list):
            continue
        for raw_spoken in readings:
            if not isinstance(raw_spoken, str):
                continue
            spoken = _RE_WHITESPACE.sub("", _RE_SANITIZE_WORD.sub("", raw_spoken.strip()))
            if not spoken:
                continue
            pair = f"{written} {spoken}"
            if pair not in seen:
                seen.add(pair)
                pairs.append(pair)

    if not pairs:
        return "", 0

    # 安全上限（エンコード後バイト長）を超えない範囲で先頭から採用
    accepted_pairs: list[str] = []
    current_encoded = ""
    dropped_count = 0
    for idx, pair in enumerate(pairs):
        candidate = "|".join(accepted_pairs + [pair])
        encoded = urllib.parse.quote(candidate, safe="")
        if len(encoded.encode("ascii")) > max_encoded_bytes:
            dropped_count = len(pairs) - idx
            break
        accepted_pairs.append(pair)
        current_encoded = encoded

    if dropped_count > 0:
        # 個人情報保護のため語句本文は出さず件数のみ警告記録する
        _logger.warning(
            "AmiVoice profileWords 上限超過のため補助辞書の一部を切り捨てました "
            "(送信=%d件, 切り捨て=%d件, 上限=%d bytes)",
            len(accepted_pairs),
            dropped_count,
            max_encoded_bytes,
        )

    return current_encoded, len(accepted_pairs)


def build_amivoice_multipart_body(
    d_param: str,
    audio_bytes: bytes,
    *,
    filename: str = "audio.ogg",
    mime_type: str = "audio/ogg",
) -> tuple[bytes, str]:
    """AmiVoice 同期 HTTP 仕様に準拠した multipart/form-data ボディを構築する。

    仕様上、音声パート（`a`）は必ずマルチパートの最終パートに配置する。
    """
    boundary = f"----MeSAAmiVoice{uuid.uuid4().hex}"
    crlf = b"\r\n"
    safe_name = re.sub(r'[\r\n"\\/]+', "_", (filename or "audio.ogg").strip()) or "audio.ogg"
    raw_mime = re.sub(r"[\r\n]+", "", (mime_type or "audio/ogg")).strip()
    safe_mime = raw_mime if _RE_MIME_TYPE.match(raw_mime) else "audio/ogg"

    parts = [
        f"--{boundary}".encode("ascii"),
        b'Content-Disposition: form-data; name="d"',
        b"",
        d_param.encode("utf-8"),
        f"--{boundary}".encode("ascii"),
        f'Content-Disposition: form-data; name="a"; filename="{safe_name}"'.encode("utf-8"),
        f"Content-Type: {safe_mime}".encode("ascii"),
        b"",
        audio_bytes,
        f"--{boundary}--".encode("ascii"),
        b"",
    ]
    body = crlf.join(parts)
    return body, f"multipart/form-data; boundary={boundary}"


def _parse_nonneg_ms(value: Any) -> Optional[int]:
    """AmiVoice 応答の starttime / endtime (ms) を非負整数へ安全に正規化する。"""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value if value >= 0 else None
    if isinstance(value, float):
        if not math.isfinite(value) or value < 0:
            return None
        return int(round(value))
    if isinstance(value, str):
        s = value.strip()
        if not s:
            return None
        try:
            fval = float(s)
        except ValueError:
            return None
        if not math.isfinite(fval) or fval < 0:
            return None
        return int(round(fval))
    return None


def format_amivoice_transcript(
    data: dict[str, Any],
    *,
    diarization_enabled: bool = True,
    silence_gap_ms: int = SEGMENT_SILENCE_GAP_MS,
    soft_max_duration_ms: int = SEGMENT_SOFT_MAX_DURATION_MS,
    hard_max_duration_ms: int = SEGMENT_HARD_MAX_DURATION_MS,
    soft_max_chars: int = SEGMENT_SOFT_MAX_CHARS,
    hard_max_chars: int = SEGMENT_HARD_MAX_CHARS,
) -> SttResult:
    """AmiVoice 応答 JSON から話者分離付きテキストとタイムスタンプ付き発話セグメントを抽出する。

    - `SttResult.text`: 従来互換（話者分離 ON かつラベルありなら `[speaker0] ...`、それ以外は `raw_text`）。
    - `SttResult.segments`: 話者切替・無音ギャップ・長発話細分化に基づく `UtteranceSegment` 列
      （話者分離 OFF 時もトークン時刻があれば自動分割してタイムスタンプ紐づけに利用できる）。
    """
    raw_text = str(data.get("text") or "").strip()

    turns: list[tuple[str, list[str]]] = []
    token_count = 0
    labeled_count = 0
    speakers_order: list[str] = []
    speakers_seen: set[str] = set()

    # 適応的発話セグメント構築用バッファ
    segments_out: list[UtteranceSegment] = []
    cur_words: list[str] = []
    cur_char_len = 0
    cur_speaker = ""
    cur_start_ms: Optional[int] = None
    cur_end_ms: Optional[int] = None
    last_known_ms: Optional[int] = None

    def _flush_segment() -> None:
        nonlocal cur_words, cur_char_len, cur_speaker, cur_start_ms, cur_end_ms
        seg_text = "".join(cur_words).strip()
        if seg_text:
            seg_start = cur_start_ms if cur_start_ms is not None else last_known_ms
            seg_end = cur_end_ms if cur_end_ms is not None else seg_start
            segments_out.append(
                UtteranceSegment(
                    index=len(segments_out) + 1,
                    text=seg_text,
                    start_ms=seg_start,
                    end_ms=seg_end,
                    speaker=cur_speaker if diarization_enabled else "",
                )
            )
        cur_words = []
        cur_char_len = 0
        cur_speaker = ""
        cur_start_ms = None
        cur_end_ms = None

    def _consume(
        tokens: list[Any],
        *,
        fallback_start_ms: Optional[int] = None,
        fallback_end_ms: Optional[int] = None,
    ) -> None:
        nonlocal token_count, labeled_count
        nonlocal cur_char_len, cur_speaker, cur_start_ms, cur_end_ms, last_known_ms
        for tok in tokens:
            if not isinstance(tok, dict):
                continue
            token_count += 1
            word = str(tok.get("written") or tok.get("text") or "")
            label = str(tok.get("label") or "").strip()
            tok_start = _parse_nonneg_ms(tok.get("starttime"))
            tok_end = _parse_nonneg_ms(tok.get("endtime"))
            if tok_start is None and fallback_start_ms is not None and not cur_words:
                tok_start = fallback_start_ms
            if tok_end is None:
                tok_end = tok_start if tok_start is not None else fallback_end_ms

            if label:
                labeled_count += 1
                if label not in speakers_seen:
                    speakers_seen.add(label)
                    speakers_order.append(label)
            if not word:
                if tok_end is not None:
                    last_known_ms = tok_end
                continue

            # 1) 従来の話者ターン結合（SttResult.text 後方互換用）
            eff_label = label or (turns[-1][0] if turns else "speaker?")
            if turns and turns[-1][0] == eff_label:
                turns[-1][1].append(word)
            else:
                turns.append((eff_label, [word]))

            # 2) 適応的発話セグメント分割（Step 2B: タイムスタンプ粒度最適化）
            seg_label = (label or cur_speaker) if diarization_enabled else ""
            should_split_before = False
            if cur_words:
                # 条件A: 話者切り替わり（話者分離 ON 時）
                if diarization_enabled and label and cur_speaker and label != cur_speaker:
                    should_split_before = True
                # 条件B: 無音ギャップ
                elif (
                    cur_end_ms is not None
                    and tok_start is not None
                    and (tok_start - cur_end_ms) >= silence_gap_ms
                ):
                    should_split_before = True
                # 条件C: 句点なし長発話のハード上限分割
                elif cur_char_len >= hard_max_chars:
                    should_split_before = True
                elif (
                    cur_start_ms is not None
                    and tok_start is not None
                    and (tok_start - cur_start_ms) >= hard_max_duration_ms
                ):
                    should_split_before = True

            if should_split_before:
                _flush_segment()
                seg_label = label if diarization_enabled else ""

            if not cur_words:
                cur_speaker = seg_label
                cur_start_ms = tok_start if tok_start is not None else last_known_ms
            elif diarization_enabled and not cur_speaker and label:
                cur_speaker = label

            cur_words.append(word)
            cur_char_len += len(word)
            if tok_end is not None:
                cur_end_ms = tok_end
                last_known_ms = tok_end
            elif tok_start is not None:
                cur_end_ms = tok_start
                last_known_ms = tok_start

            # 条件D: 句点・感嘆符等の文末でソフト上限到達時に区切る
            if word.endswith(_SENTENCE_END_CHARS):
                dur_ms = (
                    (cur_end_ms - cur_start_ms)
                    if (cur_start_ms is not None and cur_end_ms is not None)
                    else 0
                )
                if cur_char_len >= soft_max_chars or dur_ms >= soft_max_duration_ms:
                    _flush_segment()

    if isinstance(data.get("results"), list):
        for res in data["results"]:
            if isinstance(res, dict):
                res_start = _parse_nonneg_ms(res.get("starttime"))
                res_end = _parse_nonneg_ms(res.get("endtime"))
                if isinstance(res.get("tokens"), list) and res["tokens"]:
                    _consume(res["tokens"], fallback_start_ms=res_start, fallback_end_ms=res_end)
                else:
                    res_text = str(res.get("text") or "").strip()
                    if res_text:
                        _flush_segment()
                        segments_out.append(
                            UtteranceSegment(
                                index=len(segments_out) + 1,
                                text=res_text,
                                start_ms=res_start,
                                end_ms=res_end if res_end is not None else res_start,
                                speaker="",
                            )
                        )
    elif isinstance(data.get("segments"), list):
        for seg in data["segments"]:
            if isinstance(seg, dict) and isinstance(seg.get("results"), list):
                for res in seg["results"]:
                    if isinstance(res, dict) and isinstance(res.get("tokens"), list):
                        res_start = _parse_nonneg_ms(res.get("starttime"))
                        res_end = _parse_nonneg_ms(res.get("endtime"))
                        _consume(res["tokens"], fallback_start_ms=res_start, fallback_end_ms=res_end)

    _flush_segment()

    # tokens も results[].text も無く raw_text のみある応答へのフォールバック
    if not segments_out and raw_text:
        segments_out.append(
            UtteranceSegment(
                index=1,
                text=raw_text,
                start_ms=_parse_nonneg_ms(data.get("starttime")),
                end_ms=_parse_nonneg_ms(data.get("endtime")),
                speaker="",
            )
        )

    if diarization_enabled and labeled_count > 0 and turns:
        lines = [
            f"[{label}] {''.join(words).strip()}"
            for label, words in turns
            if "".join(words).strip()
        ]
        formatted_text = "\n".join(lines).strip() or raw_text
    else:
        formatted_text = raw_text

    return SttResult(
        text=formatted_text,
        raw_text=raw_text,
        speakers=tuple(speakers_order),
        labeled_token_count=labeled_count,
        total_token_count=token_count,
        provider="amivoice",
        segments=tuple(segments_out),
    )


def build_silent_wav_bytes(duration_ms: int = 200, sample_rate: int = 16000) -> bytes:
    """接続テスト用の極小無音 WAV（16kHz 16-bit モノラル PCM）をメモリ上で生成する。

    AmiVoice は発話区間のみ課金（無音区間はカウント対象外）のため、
    無料枠・従量課金を消費せずに API キーと契約状態の認証確認を行える。
    """
    n_frames = max(160, int(sample_rate * max(50, duration_ms) / 1000))
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(b"\x00\x00" * n_frames)
    return buf.getvalue()


def classify_amivoice_json_error(
    code: str,
    message: str = "",
    *,
    status_code: int = 200,
) -> ProviderApiError:
    """AmiVoice 応答 JSON の code / message を医療従事者向け日本語エラーへ分類する。"""
    safe_code = str(code or "").strip()
    safe_msg = PrivacySanitizingFilter.sanitize_text(str(message or "").strip())
    lower = safe_msg.lower()

    if safe_code.lower() == "o" or "confidence is below the threshold" in lower:
        return ProviderApiError(
            provider="amivoice",
            message="発話が検出されませんでした（無音・音量不足）",
            detail=(
                "音声から認識可能な発話を検出できませんでした（無音または音量が小さすぎる可能性があります）。\n"
                "マイクのミュート状態・入力音量をご確認のうえ、再度お試しください。元音声は安全に保持されています。"
            ),
            error_code="EMPTY_TRANSCRIPT",
            error_type="SttEmptyResult",
            error_category="API_ERROR",
            status_code=status_code,
        )

    if any(
        kw in lower
        for kw in (
            "invalid appkey",
            "appkey",
            "unauthorized",
            "authentication",
            "authorization",
            "not authorized",
            "api key",
            "apikey",
            "expired",
            "認証",
        )
    ):
        return ProviderApiError(
            provider="amivoice",
            message="AmiVoice 認証エラー",
            detail=(
                f"AmiVoice の認証に失敗しました（code={safe_code}）。\n"
                "AmiVoice APIキーが無効または入力誤りの可能性があります。\n"
                "「AI接続設定」で AmiVoice APIキーをご確認ください"
                "（新規アカウント登録直後は有効化まで 10 分程度かかる場合があります）。"
            ),
            error_code="HTTP_401",
            error_type="AmiVoiceAuthError",
            error_category="AUTH_ERROR",
            status_code=401,
        )

    if any(
        kw in lower
        for kw in (
            "credit",
            "card",
            "payment",
            "billing",
            "contract",
            "forbidden",
            "permission",
            "suspended",
            "plan",
            "limit",
            "quota",
            "クレジット",
            "契約",
            "上限",
        )
    ):
        return ProviderApiError(
            provider="amivoice",
            message="AmiVoice 契約・利用制限エラー",
            detail=(
                f"AmiVoice の契約状態または利用制限により処理できませんでした（code={safe_code}）。\n"
                "AmiVoice マイページでクレジットカード登録・プラン状態・同時接続数をご確認ください。"
                + (f"\n詳細: {safe_msg}" if safe_msg else "")
            ),
            error_code="HTTP_403",
            error_type="AmiVoiceForbiddenError",
            error_category="AUTH_ERROR",
            status_code=403,
        )

    if any(kw in lower for kw in ("grammar", "engine", "invalid parameter", "エンジン")):
        return ProviderApiError(
            provider="amivoice",
            message="AmiVoice エンジン設定エラー",
            detail=(
                f"AmiVoice の音声認識エンジンまたはパラメータ設定が不正です（code={safe_code}）。\n"
                f"詳細: {safe_msg or 'エンジン設定（-a-medical）をご確認ください。'}"
            ),
            error_code="AMIVOICE_CONFIG_ERROR",
            error_type="AmiVoiceConfigError",
            error_category="CONFIG_ERROR",
            status_code=status_code,
        )

    return ProviderApiError(
        provider="amivoice",
        message=f"AmiVoice 音声認識エラー（code={safe_code}）",
        detail=(
            f"AmiVoice 音声認識処理でエラーが返却されました（code={safe_code}）。\n"
            f"詳細: {safe_msg or '詳細は AmiVoice の設定・音声形式をご確認ください。'}"
        ),
        error_code=f"AMIVOICE_{safe_code}",
        error_type="AmiVoiceRecognitionError",
        error_category="API_ERROR",
        status_code=status_code,
    )


def classify_amivoice_http_error(status_code: int, body_text: str = "") -> ProviderApiError:
    """AmiVoice HTTP エラーを医療従事者向け日本語メッセージへ統一分類する。"""
    if status_code == 401:
        return ProviderApiError(
            provider="amivoice",
            message="AmiVoice 認証エラー",
            detail=(
                "エラー：401（AmiVoice 認証エラー）\n"
                "AmiVoice APIキーが無効または期限切れの可能性があります。「AI接続設定」で AmiVoice APIキーをご確認ください。"
            ),
            error_code="HTTP_401",
            error_type="AmiVoiceAuthError",
            error_category="AUTH_ERROR",
            status_code=status_code,
        )
    if status_code == 403:
        return ProviderApiError(
            provider="amivoice",
            message="AmiVoice アクセス権限エラー",
            detail=(
                "エラー：403（AmiVoice アクセス拒否）\n"
                "AmiVoice の契約状態・クレジットカード登録状況・APIキー権限をご確認ください"
                "（新規登録直後は反映まで 10 分ほどかかる場合があります）。"
            ),
            error_code="HTTP_403",
            error_type="AmiVoiceForbiddenError",
            error_category="AUTH_ERROR",
            status_code=status_code,
        )
    if status_code in (413, 414, 431):
        return ProviderApiError(
            provider="amivoice",
            message="AmiVoice 送信サイズ上限超過",
            detail=(
                f"エラー：{status_code}（AmiVoice リクエストサイズ超過）\n"
                "音声ファイルまたは辞書データの上限を超えました。録音時間を短くするか、補助辞書の登録語数を見直してください。"
            ),
            error_code="SIZE_EXCEEDED",
            error_type="AmiVoiceSizeError",
            error_category="CONFIG_ERROR",
            status_code=status_code,
        )
    if status_code == 429:
        return ProviderApiError(
            provider="amivoice",
            message="AmiVoice 利用制限",
            detail=(
                "エラー：429（AmiVoice レート制限・同時接続上限）\n"
                "AmiVoice API の同時利用数またはレート制限に達しました。少し時間をおいてから再度お試しください。"
            ),
            error_code="HTTP_429",
            error_type="AmiVoiceRateLimitError",
            error_category="API_ERROR",
            status_code=status_code,
        )
    if status_code in (500, 502, 503, 504):
        return ProviderApiError(
            provider="amivoice",
            message="AmiVoice 一時障害",
            detail=(
                f"エラー：{status_code}（AmiVoice 側の一時障害・高負荷）\n"
                "AmiVoice サーバー側で一時的な障害または混雑が発生しています。しばらく待ってから再度お試しください。"
            ),
            error_code="HTTP_5XX",
            error_type="AmiVoiceServerError",
            error_category="API_ERROR",
            status_code=status_code,
        )
    return ProviderApiError(
        provider="amivoice",
        message="AmiVoice 通信エラー",
        detail=(
            f"エラー：{status_code}（AmiVoice 通信エラー）\n"
            "AmiVoice 音声認識サーバーとの通信中にエラーが発生しました。接続設定とネットワーク環境をご確認ください。"
        ),
        error_code="API_ERROR",
        error_type="AmiVoiceApiError",
        error_category="API_ERROR",
        status_code=status_code,
    )


class AmiVoiceSttProvider(SttProvider):
    """AmiVoice Cloud Platform（医療・ログ保存なし同期 HTTP）プロバイダー。"""

    def __init__(
        self,
        *,
        api_key: str,
        engine: str = DEFAULT_AMIVOICE_ENGINE,
        diarization_enabled: bool = True,
        endpoint_url: str = AMIVOICE_NOLOG_URL,
        timeout_sec: float = DEFAULT_AMIVOICE_TIMEOUT_SEC,
        profile_id: str = "",
        http_client: Optional[httpx.Client] = None,
    ):
        self._api_key = (api_key or "").strip()
        self.engine = (engine or DEFAULT_AMIVOICE_ENGINE).strip()
        self.diarization_enabled = bool(diarization_enabled)
        self.endpoint_url = (endpoint_url or AMIVOICE_NOLOG_URL).strip()
        self.timeout_sec = float(timeout_sec) if timeout_sec else DEFAULT_AMIVOICE_TIMEOUT_SEC
        self.profile_id = (profile_id or "").strip()
        self._http_client = http_client

        self.validate_config()
        # ログ漏洩防止の最終防衛線として実行時シークレットへ登録
        PrivacySanitizingFilter.register_secret(self._api_key)

    def validate_config(self) -> None:
        if not self._api_key:
            raise ValueError("AmiVoice APIキーが設定されていません。設定画面から入力してください。")
        # 厳格な ZDR (nolog) 強制: 相対パス（/v1/nolog/../recognize 等）や余分なクエリも完全拒否 (Fail-Closed)
        parsed = urllib.parse.urlparse(self.endpoint_url)
        if (
            parsed.scheme != "https"
            or parsed.netloc != "acp-api.amivoice.com"
            or parsed.path != "/v1/nolog/recognize"
            or parsed.params != ""
            or parsed.query != ""
            or parsed.fragment != ""
        ):
            raise ValueError(
                f"AmiVoice の送信先はログ保存なしエンドポイント ({AMIVOICE_NOLOG_URL}) のみ許可されています。"
            )
        if not _RE_ENGINE_NAME.match(self.engine):
            raise ValueError(f"AmiVoice エンジン名の形式が不正です: {self.engine!r}")
        if self.profile_id and any(c.isspace() for c in self.profile_id):
            raise ValueError("AmiVoice profileId に空白を含めることはできません。")

    def get_endpoint_info(self) -> dict[str, Any]:
        parsed = urllib.parse.urlparse(self.endpoint_url)
        return {
            "provider": "amivoice",
            "endpoint": parsed.netloc or "acp-api.amivoice.com",
            "path": parsed.path,
            "nolog": True,
            "engine": self.engine,
            "diarization": self.diarization_enabled,
        }

    def build_domain_param(
        self,
        dictionary_data: Optional[dict[str, Any]] = None,
    ) -> str:
        """AmiVoice の `d` パラメータ文字列を構築する。"""
        d_parts = [f"grammarFileNames={self.engine}"]
        if self.diarization_enabled:
            # 同期 HTTP では speakerDiarization=True ではなく segmenterProperties=useDiarizer=1 を使用
            d_parts.append("segmenterProperties=useDiarizer=1")

        if self.profile_id:
            # 公式仕様上 profileId と profileWords の同時指定は非推奨（上書き恐れ）のため厳格排他
            encoded_pid = urllib.parse.quote(self.profile_id, safe="")
            d_parts.append(f"profileId={encoded_pid}")
        else:
            encoded_words, _ = convert_dictionary_to_profile_words(dictionary_data)
            if encoded_words:
                d_parts.append(f"profileWords={encoded_words}")

        return " ".join(d_parts)

    def transcribe(
        self,
        audio_bytes: bytes,
        *,
        mime_type: str = "audio/ogg",
        filename: str = "audio.ogg",
        dictionary_data: Optional[dict[str, Any]] = None,
        progress_callback: Optional[ProgressCallback] = None,
    ) -> SttResult:
        if not audio_bytes:
            raise ValueError("文字起こし対象の音声データが空です。")

        d_param = self.build_domain_param(dictionary_data)
        body, content_type = build_amivoice_multipart_body(
            d_param,
            audio_bytes,
            filename=filename,
            mime_type=mime_type,
        )
        headers = {
            "Authorization": f"Bearer {self._api_key}",
            "Content-Type": content_type,
        }

        t0 = time.perf_counter()
        try:
            if self._http_client is not None:
                resp = self._http_client.post(
                    self.endpoint_url,
                    content=body,
                    headers=headers,
                    timeout=self.timeout_sec,
                )
            else:
                # リダイレクト先への Bearer トークン送出防止のため follow_redirects=False を明示
                with httpx.Client(timeout=self.timeout_sec, follow_redirects=False) as client:
                    resp = client.post(
                        self.endpoint_url,
                        content=body,
                        headers=headers,
                    )
        except httpx.TimeoutException as exc:
            raise ProviderApiError(
                provider="amivoice",
                message="AmiVoice 音声認識タイムアウト",
                detail=(
                    "エラー：タイムアウト（AmiVoice 音声認識中）\n"
                    "AmiVoice サーバーからの文字起こし応答待機時間が上限を超えました。"
                    "録音時間を短くするか、通信環境をご確認のうえ再度お試しください。元音声は安全に保持されています。"
                ),
                error_code="TIMEOUT",
                error_type="TimeoutException",
                error_category="NETWORK_ERROR",
            ) from exc
        except httpx.RequestError as exc:
            raise ProviderApiError(
                provider="amivoice",
                message="AmiVoice ネットワーク接続エラー",
                detail=(
                    "エラー：ネットワーク接続失敗（AmiVoice 音声認識中）\n"
                    "AmiVoice サーバー（acp-api.amivoice.com）への接続を確立できませんでした。"
                    "PC のインターネット接続やプロキシ設定をご確認ください。元音声は安全に保持されています。"
                ),
                error_code="NETWORK_ERROR",
                error_type="RequestError",
                error_category="NETWORK_ERROR",
            ) from exc
        elapsed = time.perf_counter() - t0

        if resp.status_code >= 400:
            raise classify_amivoice_http_error(resp.status_code, resp.text)

        try:
            data = resp.json()
        except Exception as exc:
            raise ProviderApiError(
                provider="amivoice",
                message="AmiVoice 応答解析エラー",
                detail="AmiVoice サーバーからの応答 JSON を解析できませんでした。",
                error_code="INVALID_RESPONSE",
                error_type="AmiVoiceDecodeError",
                error_category="API_ERROR",
                status_code=resp.status_code,
            ) from exc

        if not isinstance(data, dict):
            raise ProviderApiError(
                provider="amivoice",
                message="AmiVoice 応答形式エラー",
                detail="AmiVoice サーバーから予期しない形式の応答が返却されました。",
                error_code="INVALID_RESPONSE",
                error_type="AmiVoiceFormatError",
                error_category="API_ERROR",
                status_code=resp.status_code,
            )

        err_code = str(data.get("code") or "").strip()
        if err_code:
            raise classify_amivoice_json_error(
                err_code,
                str(data.get("message") or ""),
                status_code=resp.status_code,
            )

        parsed = format_amivoice_transcript(data, diarization_enabled=self.diarization_enabled)
        if not (parsed.text or "").strip():
            raise ProviderApiError(
                provider="amivoice",
                message="発話が検出されませんでした（無音・音量不足）",
                detail=(
                    "音声から文字起こしテキストを取得できませんでした（無音または音量が小さすぎる可能性があります）。\n"
                    "マイクのミュート状態・入力音量をご確認のうえ、再度お試しください。元音声は安全に保持されています。"
                ),
                error_code="EMPTY_TRANSCRIPT",
                error_type="SttEmptyResult",
                error_category="API_ERROR",
                status_code=resp.status_code,
            )
        return SttResult(
            text=parsed.text,
            raw_text=parsed.raw_text,
            speakers=parsed.speakers,
            labeled_token_count=parsed.labeled_token_count,
            total_token_count=parsed.total_token_count,
            engine=self.engine,
            provider="amivoice",
            elapsed_sec=elapsed,
            segments=parsed.segments,
        )

    def test_connection(self) -> dict[str, Any]:
        """0.2秒の極小無音 WAV を /v1/nolog/recognize へ送信して AmiVoice APIキー・契約状態を検証する。"""
        silent_wav = build_silent_wav_bytes(duration_ms=200)
        d_param = f"grammarFileNames={self.engine}"
        body, content_type = build_amivoice_multipart_body(
            d_param,
            silent_wav,
            filename="ping.wav",
            mime_type="audio/wav",
        )
        headers = {
            "Authorization": f"Bearer {self._api_key}",
            "Content-Type": content_type,
        }
        ping_timeout = min(self.timeout_sec, 20.0)
        try:
            t0 = time.perf_counter()
            if self._http_client is not None:
                resp = self._http_client.post(
                    self.endpoint_url,
                    content=body,
                    headers=headers,
                    timeout=ping_timeout,
                )
            else:
                # リダイレクト先への Bearer トークン送出防止のため follow_redirects=False を明示
                with httpx.Client(timeout=ping_timeout, follow_redirects=False) as client:
                    resp = client.post(
                        self.endpoint_url,
                        content=body,
                        headers=headers,
                    )
            elapsed = time.perf_counter() - t0

            if resp.status_code >= 400:
                raise classify_amivoice_http_error(resp.status_code, resp.text)

            try:
                data = resp.json()
            except Exception as exc:
                raise ProviderApiError(
                    provider="amivoice",
                    message="AmiVoice 応答解析エラー",
                    detail="AmiVoice サーバーからの応答 JSON を解析できませんでした。",
                    error_code="INVALID_RESPONSE",
                    error_type="AmiVoiceDecodeError",
                    error_category="API_ERROR",
                    status_code=resp.status_code,
                ) from exc

            if not isinstance(data, dict):
                raise ProviderApiError(
                    provider="amivoice",
                    message="AmiVoice 応答形式エラー",
                    detail="AmiVoice サーバーから予期しない形式の応答が返却されました。",
                    error_code="INVALID_RESPONSE",
                    error_type="AmiVoiceFormatError",
                    error_category="API_ERROR",
                    status_code=resp.status_code,
                )

            err_code = str(data.get("code") or "").strip()
            # AmiVoice 同期 HTTP 仕様:
            # - code == "" : 正常認識
            # - code == "o" : 認証・契約・エンジン接続は正常通過し、無音（発話0秒＝無料枠消費ゼロ）のため信頼度閾値未満で棄却
            # いずれも認証・接続疎通としては正常完了とみなす（code == "-" 等の認証/契約エラーは確実に失敗扱い）。
            if err_code and err_code.lower() != "o":
                raise classify_amivoice_json_error(
                    err_code,
                    str(data.get("message") or ""),
                    status_code=resp.status_code,
                )

            return {
                "success": True,
                "provider": "amivoice",
                "message": "AmiVoice 疎通確認成功",
                "elapsed": elapsed,
                "detail": f"AmiVoice (nolog / {self.engine}): OK ({elapsed:.2f}s)",
            }
        except ProviderApiError as pe:
            res: dict[str, Any] = {
                "success": False,
                "provider": "amivoice",
                "message": pe.message,
                "detail": pe.detail,
                "error_type": pe.error_type,
                "error_code": pe.error_code,
                "error_category": pe.error_category,
            }
            if pe.status_code is not None:
                res["status_code"] = pe.status_code
            return res
        except httpx.TimeoutException:
            return {
                "success": False,
                "provider": "amivoice",
                "message": "AmiVoice 通信タイムアウト",
                "detail": (
                    "エラー：タイムアウト\n"
                    "AmiVoice サーバーからの応答待機時間が上限を超えました。通信環境をご確認のうえ、再度お試しください。"
                ),
                "error_code": "TIMEOUT",
                "error_type": "TimeoutException",
                "error_category": "NETWORK_ERROR",
            }
        except httpx.RequestError:
            return {
                "success": False,
                "provider": "amivoice",
                "message": "AmiVoice ネットワーク接続エラー",
                "detail": (
                    "エラー：ネットワーク接続失敗\n"
                    "AmiVoice サーバー（acp-api.amivoice.com）への接続を確立できませんでした。インターネット接続やプロキシ設定をご確認ください。"
                ),
                "error_code": "NETWORK_ERROR",
                "error_type": "RequestError",
                "error_category": "NETWORK_ERROR",
            }
        except Exception as exc:
            return {
                "success": False,
                "provider": "amivoice",
                "message": "AmiVoice 接続エラー",
                "detail": f"エラー：接続エラー（{type(exc).__name__}）\n{PrivacySanitizingFilter.sanitize_text(str(exc))}",
                "error_type": type(exc).__name__,
                "error_code": "CONNECTION_ERROR",
                "error_category": "API_ERROR",
            }
