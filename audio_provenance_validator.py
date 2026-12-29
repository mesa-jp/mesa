"""
MeSA Audio Provenance Validator モジュール (v2.5.0 / .mesaenc + レガシー MESA WAV 統合検証エンジン)
インメモリにおける音声出自（`.mesaenc` AES-256-GCM コンテナ / レガシー MESA チャンク HMAC 署名・
PCM SHA-256・KeyID・環境タグ）の完全検証エンジン。

【設計原則】
1. 完全インメモリ検証: ディスク再読み込みを行わず、メモリ上の一括バイナリに対して構造・復号・署名を検証。
2. `.mesaenc` 優先判定 (マジック `b"MSEN"`):
   - 外部選択 (`is_external=True`) であっても `b"MSEN"` を最優先で検証し、本番 `.mesaenc` のテスト環境への
     すり替え送信や未署名格下げを完全に遮断する。
   - 復号済み平文 PCM は `bytearray` として `details["verified_pcm"]` へ返し、送信側 (`AudioProcessor`) の
     `finally` でベストエフォートのゼロ埋め解放と連動させる。
   - 「生存中の異常停止 (`VALID_INTERRUPTED`: `is_interrupted=True, is_crash_recovered=False`)」と
     「電源断・強制終了のクラッシュ復旧 (`INCOMPLETE_CRASH`: `is_interrupted=False, is_crash_recovered=True`)」
     を明確に分離して `details` へ返す。
3. 改ざん検知の最優先: 署名・認証タグ・連番・環境タグ不一致は絶対に未署名扱いへ格下げせず `TAMPERED` として遮断。
4. TEST/PROD 厳格分離: 選択経路やファイル名に依存せず、内部認証情報に基づいて環境不一致送信を遮断。
5. 未署名音声ポリシー: TEST モードのみ警告・明示同意を条件に許可。PROD モードは未署名送信を全面禁止。
"""

from __future__ import annotations

import hashlib
import hmac
import struct
from enum import Enum, IntEnum
from typing import Any, Dict, Optional, Tuple, Union

from recording_key_store import ENV_PROD, RecordingKeyStore

MESA_FOURCC = b"mesa"
MESA_CHUNK_SIZE = 112
MESA_TOTAL_CHUNK_LEN = 120
MESAENC_MAGIC = b"MSEN"

# MESA v1 形式 (既存互換用)
MESA_V1_PAYLOAD_FORMAT = "<4sHH8s16sqIHH32s32s"
MESA_V1_HEADER_FORMAT = "<4sHH8s16sqIHH32s"

# MESA v2 形式 (v5.2 確定仕様)
MESA_V2_PAYLOAD_FORMAT = "<4sHBB8s16sqIHH32s32s"
MESA_V2_HEADER_FORMAT = "<4sHBB8s16sqIHH32s"

# 後方互換用エイリアス
MESA_PAYLOAD_FORMAT = MESA_V2_PAYLOAD_FORMAT
MESA_HEADER_FORMAT = MESA_V2_HEADER_FORMAT


class RecordingStatus(IntEnum):
    """MESA 録音終了状態 (0: 未確定/不明, 1: 正常終了, 2: 中断/異常終了)"""
    UNKNOWN = 0
    COMPLETED = 1
    INTERRUPTED = 2


class ProvenanceStatus(str, Enum):
    """音声出自ステータス"""
    VERIFIED_PROD = "VERIFIED_PROD"
    VERIFIED_TEST = "VERIFIED_TEST"
    UNSIGNED_LEGACY = "UNSIGNED_LEGACY"
    UNSIGNED_UNKNOWN = "UNSIGNED_UNKNOWN"
    UNSIGNED_FAULT_RECORDING = "UNSIGNED_FAULT_RECORDING"
    UNVERIFIABLE_KEY_ID = "UNVERIFIABLE_KEY_ID"
    TAMPERED = "TAMPERED"
    INVALID_WAV = "INVALID_WAV"


class AudioProvenanceValidator:
    """インメモリ音声データの出自検証と送信制御判定クラス（`.mesaenc` / レガシー WAV 両対応）。"""

    def __init__(
        self,
        active_key: Optional[Union[bytes, str]] = None,
        active_key_id: Optional[Union[bytes, str]] = None,
        *,
        key_store: Optional[RecordingKeyStore] = None,
    ):
        """
        バリデータを初期化。

        :param active_key: レガシー WAV HMAC 検証用のアクティブ秘密鍵 (32バイトバイナリまたは64文字16進文字列)
        :param active_key_id: レガシー WAV アクティブ鍵の KeyID (16文字16進文字列または8バイトバイナリ)
        :param key_store: `.mesaenc` コンテナの復号・検証に使用する DEK ストア (`RecordingKeyStore`)
        """
        self.key_store = key_store

        if isinstance(active_key, str):
            self.active_key = bytes.fromhex(active_key) if len(active_key) == 64 else active_key.encode("utf-8")
        else:
            self.active_key = active_key

        if isinstance(active_key_id, str):
            self.active_key_id = bytes.fromhex(active_key_id) if len(active_key_id) == 16 else active_key_id.encode("utf-8")[:8]
        elif isinstance(active_key_id, bytes):
            self.active_key_id = active_key_id[:8]
        else:
            self.active_key_id = None

        if self.active_key_id and len(self.active_key_id) < 8:
            self.active_key_id = self.active_key_id.ljust(8, b"\x00")

    def _validate_mesaenc_in_memory(
        self,
        raw_bytes: bytes | bytearray | memoryview,
        *,
        allow_unrecovered_crash_tail: bool = False,
    ) -> Tuple[ProvenanceStatus, Dict[str, Any]]:
        """`.mesaenc` (先頭 `b"MSEN"`) バイナリを完全検証・復号して `ProvenanceStatus` へ写像する。"""
        from encrypted_audio_container import (
            ContainerStatus,
            decrypt_and_verify_mesaenc,
        )

        if self.key_store is None:
            return ProvenanceStatus.UNVERIFIABLE_KEY_ID, {
                "format": "mesaenc",
                "container_status": ContainerStatus.KEY_STORE_ERROR.value,
                "reason": "暗号化音声 (.mesaenc) の復号鍵ストア (key_store) が未設定のため検証できません。",
            }

        res = decrypt_and_verify_mesaenc(
            raw_bytes,
            self.key_store,
            allow_incomplete_crash=True,
        )

        if res.status == ContainerStatus.TAMPERED:
            res.clear_pcm()
            return ProvenanceStatus.TAMPERED, {
                "format": "mesaenc",
                "container_status": res.status.value,
                "reason": res.reason or "暗号化音声コンテナの改ざんまたは認証不一致を検知しました。",
            }

        if res.status in (ContainerStatus.KEY_MISSING, ContainerStatus.KEY_STORE_ERROR):
            res.clear_pcm()
            return ProvenanceStatus.UNVERIFIABLE_KEY_ID, {
                "format": "mesaenc",
                "container_status": res.status.value,
                "rec_id": res.header.rec_id if res.header else None,
                "reason": res.reason or "対応する復号鍵 (DEK) が取得できないため検証できません。",
            }

        if res.status in (
            ContainerStatus.UNSUPPORTED_VERSION,
            ContainerStatus.INVALID_FORMAT,
            ContainerStatus.INCOMPLETE_EMPTY,
            ContainerStatus.SIZE_EXCEEDED,
        ):
            res.clear_pcm()
            return ProvenanceStatus.INVALID_WAV, {
                "format": "mesaenc",
                "container_status": res.status.value,
                "reason": res.reason or "暗号化音声コンテナの形式が不正または未対応です。",
            }

        if res.status == ContainerStatus.INCOMPLETE_CRASH:
            # 末尾に未完了書きかけバイトが残存する「未復旧」ファイルは、
            # 起動時復旧 (`recover_crashed_mesaenc_file`) を経るか明示許可がない限り Fail-Closed で拒否する。
            if res.truncated_tail_bytes > 0 and not allow_unrecovered_crash_tail:
                res.clear_pcm()
                return ProvenanceStatus.INVALID_WAV, {
                    "format": "mesaenc",
                    "container_status": res.status.value,
                    "is_crash_recovered": True,
                    "is_interrupted": False,
                    "truncated_tail_bytes": res.truncated_tail_bytes,
                    "reason": (
                        f"未復旧のクラッシュ中断ファイルです（末尾未完了バイト: {res.truncated_tail_bytes}B）。"
                        "復旧処理を実行してから送信してください。"
                    ),
                }

        if res.header is None or res.pcm_data is None:
            res.clear_pcm()
            return ProvenanceStatus.INVALID_WAV, {
                "format": "mesaenc",
                "container_status": res.status.value,
                "reason": "復号結果のヘッダまたは音声データが欠落しています。",
            }

        is_interrupted_flag = res.status == ContainerStatus.VALID_INTERRUPTED
        is_crash_recovered_flag = res.status == ContainerStatus.INCOMPLETE_CRASH

        details: Dict[str, Any] = {
            "format": "mesaenc",
            "container_status": res.status.value,
            "env": res.header.env,
            "origin_env": 1 if res.header.env == ENV_PROD else 2,
            "uuid": res.header.rec_id,
            "rec_id": res.header.rec_id,
            "timestamp_utc": res.header.created_utc_ms,
            "pcm_len": len(res.pcm_data),
            "verified_pcm": res.pcm_data,  # bytearray: AudioProcessor の finally でゼロ埋め解放
            "samplerate": res.header.sample_rate,
            "channels": res.header.channels,
            "mesa_version": res.header.format_version,
            "recording_status": res.recording_status,
            "is_interrupted": is_interrupted_flag,
            "is_crash_recovered": is_crash_recovered_flag,
            "truncated_tail_bytes": res.truncated_tail_bytes,
            "frame_count": res.frame_count,
            "duration_sec": res.duration_sec,
        }

        if res.header.env == ENV_PROD:
            return ProvenanceStatus.VERIFIED_PROD, details
        return ProvenanceStatus.VERIFIED_TEST, details

    def validate_in_memory(
        self,
        raw_bytes: bytes,
        filename: Optional[str] = None,
        is_external: bool = False,
        *,
        allow_unrecovered_crash_tail: bool = False,
    ) -> Tuple[ProvenanceStatus, Dict[str, Any]]:
        """
        メモリ上の音声バイナリ（`.mesaenc` または WAV）を一括パースし、出自および完全性を検証。
        戻り値: (ProvenanceStatus, 詳細辞書)
        """
        if not raw_bytes:
            return ProvenanceStatus.INVALID_WAV, {"reason": "ファイルが空です"}

        # 0. 暗号化コンテナ `.mesaenc` (先頭 `b"MSEN"` または拡張子 `.mesaenc`) は
        #    外部選択 (`is_external=True`) であっても最優先で検証し、本番音声の未署名格下げを防ぐ。
        is_mesaenc_magic = len(raw_bytes) >= 4 and raw_bytes[:4] == MESAENC_MAGIC
        is_mesaenc_ext = bool(filename and filename.lower().endswith(".mesaenc"))
        if is_mesaenc_magic or is_mesaenc_ext:
            return self._validate_mesaenc_in_memory(
                raw_bytes,
                allow_unrecovered_crash_tail=allow_unrecovered_crash_tail,
            )

        # 外部音声の安全判定：
        # 外部選択されたファイルに MESA 署名チャンク (b"mesa") が一切存在しない場合、
        # 非WAV (MP3/M4A/AAC等) または外部録音WAV (メタデータ付き) として安全に未署名 (UNSIGNED_UNKNOWN) 判定
        if is_external and MESA_FOURCC not in raw_bytes:
            return ProvenanceStatus.UNSIGNED_UNKNOWN, {
                "reason": "外部音声ファイル (未署名)",
                "is_external": True,
            }

        if len(raw_bytes) < 44:
            if is_external:
                return ProvenanceStatus.UNSIGNED_UNKNOWN, {
                    "reason": "外部音声ファイル (未署名)",
                    "is_external": True,
                }
            return ProvenanceStatus.INVALID_WAV, {"reason": "ファイルサイズが小さすぎます (44B未満)"}

        # 1. RIFF WAVE 固定ヘッダ検証
        riff_magic = raw_bytes[0:4]
        wave_magic = raw_bytes[8:12]
        fmt_magic = raw_bytes[12:16]
        data_magic = raw_bytes[36:40]

        if riff_magic != b"RIFF" or wave_magic != b"WAVE" or fmt_magic != b"fmt " or data_magic != b"data":
            return ProvenanceStatus.INVALID_WAV, {"reason": "RIFF WAVE 構造が不正です"}

        try:
            fmt_chunk_size = struct.unpack("<I", raw_bytes[16:20])[0]
            (audio_format, channels, samplerate, byterate,
             blockalign, bitspersample) = struct.unpack("<HHIIHH", raw_bytes[20:36])
            data_size = struct.unpack("<I", raw_bytes[40:44])[0]
        except Exception as e:
            return ProvenanceStatus.INVALID_WAV, {"reason": f"WAV ヘッダ展開エラー: {e}"}

        if fmt_chunk_size != 16:
            return ProvenanceStatus.INVALID_WAV, {"reason": f"非標準の fmt チャンクサイズです ({fmt_chunk_size})"}

        if audio_format != 1 or bitspersample != 16:
            return ProvenanceStatus.INVALID_WAV, {"reason": "16-bit PCM 形式のみサポートされています"}

        if channels not in (1, 2) or samplerate <= 0:
            return ProvenanceStatus.INVALID_WAV, {
                "reason": f"不正な音声パラメータです (channels={channels}, samplerate={samplerate})"
            }

        if len(raw_bytes) < 44 + data_size:
            return ProvenanceStatus.INVALID_WAV, {"reason": "data チャンクのサイズがファイル長を超過しています"}

        pcm_bytes = raw_bytes[44 : 44 + data_size]

        # 2. 末尾 MESA チャンクの検査
        has_mesa_at_tail = False
        if len(raw_bytes) >= 44 + MESA_TOTAL_CHUNK_LEN:
            tail_candidate = raw_bytes[-MESA_TOTAL_CHUNK_LEN:]
            if tail_candidate[0:4] == MESA_FOURCC:
                has_mesa_at_tail = True
                if len(raw_bytes) != 44 + data_size + MESA_TOTAL_CHUNK_LEN:
                    return ProvenanceStatus.TAMPERED, {
                        "reason": "data チャンクと MESA チャンクの間に余剰バイトまたは構造不一致を検知"
                    }
                chunk_size = struct.unpack("<I", tail_candidate[4:8])[0]
                if chunk_size != MESA_CHUNK_SIZE:
                    return ProvenanceStatus.TAMPERED, {
                        "reason": f"MESA チャンク長不一致: {chunk_size} != {MESA_CHUNK_SIZE}"
                    }

                payload = tail_candidate[8:120]
                if len(payload) < 6:
                    return ProvenanceStatus.TAMPERED, {"reason": "MESA ペイロード長不足"}

                magic, version = struct.unpack("<4sH", payload[0:6])
                if magic != b"MESA":
                    return ProvenanceStatus.TAMPERED, {"reason": "MESA マジックバイト不一致"}

                if version == 1:
                    try:
                        (magic, version, origin_env, key_id, rec_uuid,
                         ts_utc, s_rate, n_chan, b_per_samp,
                         pcm_sha, sig) = struct.unpack(MESA_V1_PAYLOAD_FORMAT, payload)
                        rec_status = RecordingStatus.UNKNOWN
                    except Exception as e:
                        return ProvenanceStatus.TAMPERED, {"reason": f"MESA v1 ペイロード破損: {e}"}
                elif version == 2:
                    try:
                        (magic, version, origin_env, raw_rec_status, key_id, rec_uuid,
                         ts_utc, s_rate, n_chan, b_per_samp,
                         pcm_sha, sig) = struct.unpack(MESA_V2_PAYLOAD_FORMAT, payload)
                        try:
                            rec_status = RecordingStatus(raw_rec_status)
                        except ValueError:
                            # 未知のStatus値を正常終了と解釈しない
                            rec_status = RecordingStatus.UNKNOWN
                    except Exception as e:
                        return ProvenanceStatus.TAMPERED, {"reason": f"MESA v2 ペイロード破損: {e}"}
                else:
                    return ProvenanceStatus.TAMPERED, {"reason": f"未サポートの MESA バージョン: {version}"}

                # KeyID 照合
                if not self.active_key_id or key_id != self.active_key_id:
                    return ProvenanceStatus.UNVERIFIABLE_KEY_ID, {
                        "reason": "KeyID mismatch",
                        "file_key_id": key_id.hex(),
                    }

                # HMAC 照合
                header_80 = payload[:80]
                if not self.active_key:
                    return ProvenanceStatus.UNVERIFIABLE_KEY_ID, {"reason": "No active key"}

                expected_sig = hmac.new(self.active_key, header_80, hashlib.sha256).digest()
                if not hmac.compare_digest(sig, expected_sig):
                    return ProvenanceStatus.TAMPERED, {"reason": "HMAC signature mismatch"}

                # PCM SHA-256 照合
                actual_pcm_sha = hashlib.sha256(pcm_bytes).digest()
                if not hmac.compare_digest(pcm_sha, actual_pcm_sha):
                    return ProvenanceStatus.TAMPERED, {"reason": "PCM SHA-256 mismatch"}

                # 音声フォーマット照合
                if s_rate != samplerate or n_chan != channels or b_per_samp != bitspersample:
                    return ProvenanceStatus.TAMPERED, {"reason": "PCM フォーマット情報改変検知"}

                details = {
                    "format": "wav",
                    "env": "PROD" if origin_env == 1 else "TEST",
                    "origin_env": origin_env,
                    "uuid": rec_uuid.hex(),
                    "timestamp_utc": ts_utc,
                    "pcm_len": len(pcm_bytes),
                    "verified_pcm": pcm_bytes,
                    "samplerate": samplerate,
                    "channels": channels,
                    "mesa_version": version,
                    "recording_status": rec_status,
                    "is_interrupted": (rec_status == RecordingStatus.INTERRUPTED),
                    "is_crash_recovered": False,
                }

                if origin_env == 1:
                    return ProvenanceStatus.VERIFIED_PROD, details
                elif origin_env == 2:
                    return ProvenanceStatus.VERIFIED_TEST, details
                else:
                    return ProvenanceStatus.TAMPERED, {"reason": f"不正な OriginEnv: {origin_env}"}

        # 3. data チャンク終端以降に mesa が含まれる場合（中途半端なチャンク・破損・位置異常）
        if not has_mesa_at_tail and MESA_FOURCC in raw_bytes[44 + data_size:]:
            return ProvenanceStatus.TAMPERED, {"reason": "不完全または位置異常の MESA チャンクを検知"}

        # 4. MESA チャンクが一切存在しない場合（未署名音声）
        details = {
            "format": "wav",
            "pcm_len": len(pcm_bytes),
            "verified_pcm": pcm_bytes,
            "samplerate": samplerate,
            "channels": channels,
        }

        if filename:
            fn = filename.lower()
            if "_unsigned_" in fn:
                return ProvenanceStatus.UNSIGNED_FAULT_RECORDING, details
            if "legacy" in fn:
                return ProvenanceStatus.UNSIGNED_LEGACY, details

        return ProvenanceStatus.UNSIGNED_UNKNOWN, details

    @staticmethod
    def _classify_env(current_env: Any) -> Optional[str]:
        """環境文字列を明示的に 'PROD' / 'TEST' のみへ分類する（未知・空・None は None）。"""
        if current_env is None:
            return None
        clean = str(current_env).strip().upper()
        if clean in ("PROD", "PRODUCTION"):
            return "PROD"
        if clean == "TEST":
            return "TEST"
        return None

    def requires_user_consent(
        self,
        status: ProvenanceStatus,
        current_env: str,
        is_external: bool = False,
    ) -> bool:
        """指定された音声ステータスにおいて利用者の明示的同意が必要か判定"""
        env_kind = self._classify_env(current_env)
        if env_kind == "TEST" and status in (
            ProvenanceStatus.UNSIGNED_UNKNOWN,
            ProvenanceStatus.UNSIGNED_FAULT_RECORDING,
            ProvenanceStatus.UNSIGNED_LEGACY,
        ):
            return True
        return False

    def is_transmission_permitted(
        self,
        status: ProvenanceStatus,
        current_env: str,
        is_external: bool = False,
        user_consented: bool = False,
    ) -> bool:
        """
        送信可否判定 (v5.1 / v2.5.0 改定ポリシー)
        - VERIFIED_PROD: PROD環境のみ許可。TEST環境は全経路で絶対拒否。
        - VERIFIED_TEST: TEST環境のみ許可。PROD環境は拒否。
        - 未署名音声 (UNSIGNED_*): TEST環境のみ明示的同意 (user_consented=True) で許可。PROD環境は全面禁止。
        - TAMPERED, UNVERIFIABLE_KEY_ID, INVALID_WAV: 全環境・全経路で送信絶対拒否。
        - 未知・空・None の current_env は Fail-Closed で拒否。
        """
        env_kind = self._classify_env(current_env)
        if env_kind is None:
            return False
        is_prod = env_kind == "PROD"
        is_test = env_kind == "TEST"

        if status == ProvenanceStatus.VERIFIED_PROD:
            return is_prod

        if status == ProvenanceStatus.VERIFIED_TEST:
            return is_test

        if status in (
            ProvenanceStatus.UNSIGNED_UNKNOWN,
            ProvenanceStatus.UNSIGNED_FAULT_RECORDING,
            ProvenanceStatus.UNSIGNED_LEGACY,
        ):
            if is_prod:
                return False
            return bool(user_consented)

        return False
