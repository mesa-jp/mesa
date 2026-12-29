"""
MeSA AudioRecorder モジュール (完全寛容型ライセンス版 / Python 3.14)
sounddevice + NumPy 2.5.4 による安全な録音モジュール

【特徴】
1. オンザフライ暗号化録音 (`.mesaenc` Format v1):
   - `key_store` (`RecordingKeyStore`) 指定時は、専用ライタースレッド内で `EncryptedAudioWriter` を用い
     約 3 秒チャンクごとに AES-256-GCM 暗号化・追記・`flush` を行う（平文 `.wav` および `.meta` を一切生成しない）。
   - PortAudio リアルタイムコールバック内では暗号化・ファイル I/O を一切行わず、非ブロッキングキュー経由で
     音飛びを防止する。
2. 完全オンメモリ録音 (`in_memory=True`):
   - マイク設定ダイアログの 5 秒テスト録音向けに、ディスク・資格情報マネージャーに一切書き込まず
     上限付き `bytearray` へ直接収録し、キャンセル・終了時にゼロ埋め解放する。
3. LGPL 排除・省電力抑止:
   - soundfile / libsndfile を完全排除。録音中は Windows のスリープ（クラムシェル含む）を抑止。
"""

from __future__ import annotations

import atexit
import datetime
import hashlib
import hmac
import json
import os
import queue
import sys
import threading
import time
import uuid
from typing import Optional

import numpy as np
import sounddevice as sd

from encrypted_audio_container import (
    DEFAULT_CHUNK_SECONDS,
    EncryptedAudioWriter,
    MESAENC_EXTENSION,
    secure_zero_bytearray,
)
from recording_key_store import (
    RecordingKeyStore,
    generate_rec_id_hex,
)
from safe_wave_writer import RecordingStatus, SafeWaveWriter

# オンメモリ録音（5 秒マイクテスト等）の安全上限: 16kHz 16-bit mono 15 秒相当 (480 KB)
DEFAULT_MAX_IN_MEMORY_PCM_BYTES = 16000 * 2 * 15

# Windows sleep prevention flags
ES_CONTINUOUS = 0x80000000
ES_SYSTEM_REQUIRED = 0x00000001


if sys.platform == "win32":
    import ctypes
    from ctypes import wintypes

    _k32 = ctypes.windll.kernel32
    _k32.SetThreadExecutionState.argtypes = [wintypes.DWORD]
    _k32.SetThreadExecutionState.restype = wintypes.DWORD


def _prevent_sleep(enable: bool):
    """Prevent system from going into sleep mode while recording (clamshell mode support)."""
    if sys.platform == "win32":
        try:
            if enable:
                # Prevent sleep, allow display to turn off
                _k32.SetThreadExecutionState(ES_CONTINUOUS | ES_SYSTEM_REQUIRED)
            else:
                # Restore default power management state
                _k32.SetThreadExecutionState(ES_CONTINUOUS)
        except Exception:
            pass


def _remove_file_with_retry(filepath: str | None, max_attempts: int = 5) -> bool:
    """Windows Defender 等の一時ロックに配慮し短いリトライ付きでファイルを削除する。"""
    if not filepath or not os.path.exists(filepath):
        return True
    for attempt in range(max_attempts):
        try:
            os.remove(filepath)
            return True
        except FileNotFoundError:
            return True
        except OSError:
            if attempt < max_attempts - 1:
                time.sleep(0.03 + 0.02 * attempt)
    return False


# プロセス終了時の確実な省電力状態復帰（フェイルセーフ）
if sys.platform == "win32":
    atexit.register(_prevent_sleep, False)


class DeviceUnavailableError(RuntimeError):
    """Raised when a specific selected microphone cannot be opened or is disconnected."""
    pass


class AudioRecorder:
    def __init__(
        self,
        output_dir: Optional[str],
        sample_rate: int = 16000,
        channels: int = 1,
        *,
        key_store: Optional[RecordingKeyStore] = None,
        chunk_seconds: float = DEFAULT_CHUNK_SECONDS,
        in_memory: bool = False,
        max_in_memory_bytes: int = DEFAULT_MAX_IN_MEMORY_PCM_BYTES,
    ):
        if in_memory and key_store is not None:
            raise ValueError("in_memory=True と key_store は同時に指定できません。")
        if not in_memory and not output_dir:
            raise ValueError("ファイル録音モードでは output_dir の指定が必要です。")

        self.output_dir = output_dir
        self.sample_rate = sample_rate
        self.channels = channels
        self.key_store = key_store
        self.chunk_seconds = chunk_seconds
        self.in_memory = bool(in_memory)
        self.max_in_memory_bytes = int(max_in_memory_bytes)

        self.is_recording = False
        self.q: queue.Queue = queue.Queue()
        self.vu_queue: queue.Queue = queue.Queue(maxsize=1)

        self.start_time = None
        self.end_time = None
        self.filename = None
        self.filepath = None
        self.meta_filepath = None
        self.rec_id: Optional[str] = None
        self.active_rec_id: Optional[str] = None
        self._in_memory_pcm: Optional[bytearray] = None

        self._stream = None
        self._writer_thread = None
        self._writer_init_event = None
        self.write_error = None
        self.env = "TEST"
        self.key_info = None
        self.current_volume = 0.0
        self.last_callback_time = 0.0
        self.callback_count = 0
        self.total_frames = 0
        self.last_status = None
        self.callback_error = None
        self.input_overflow_detected = False
        self._target_status = RecordingStatus.UNKNOWN
        self._is_cancelled = False
        self._stopping = False

        if not self.in_memory and self.output_dir and not os.path.exists(self.output_dir):
            os.makedirs(self.output_dir, exist_ok=True)

    @property
    def uses_encrypted_container(self) -> bool:
        """オンザフライ `.mesaenc` 暗号化録音モードか否か。"""
        return (not self.in_memory) and (self.key_store is not None)

    def __del__(self):
        try:
            if getattr(self, "is_recording", False):
                self.stop_recording()
        except Exception:
            pass

    def _callback(self, indata, frames, time_info, status):
        """PortAudio の高優先度リアルタイムスレッドから呼び出されるコールバック。

        ここでは暗号化・ファイル I/O を一切行わず、コピー済み PCM をキューへ投入し
        VU メーター値を非ブロッキング更新するのみに留める（音飛び防止）。
        """
        self.last_callback_time = time.time()
        self.callback_count += 1
        self.total_frames += frames

        if status:
            self.last_status = str(status)
            if getattr(status, "input_overflow", False):
                self.input_overflow_detected = True

        # 録音バッファキューへ追加
        try:
            self.q.put(indata.copy())
        except Exception as e:
            if not self.callback_error:
                self.callback_error = e

        # VU メーター用音量計算 (int16: -32768 ~ 32767; int32 へ昇格して -32768 オーバーフローを防ぐ)
        if len(indata) > 0:
            try:
                max_amp = float(np.max(np.abs(indata.astype(np.int32))))
                norm_vol = min(1.0, max_amp / 32768.0)
                self.current_volume = norm_vol

                # 非ブロッキング drop-oldest パターン (GUI が遅れてもコールバックは絶対ブロックしない)
                try:
                    self.vu_queue.put_nowait(norm_vol)
                except queue.Full:
                    try:
                        self.vu_queue.get_nowait()
                    except queue.Empty:
                        pass
                    try:
                        self.vu_queue.put_nowait(norm_vol)
                    except queue.Full:
                        pass
            except Exception:
                pass

    def _in_memory_writing_thread(self):
        """Queue から PCM データを取得し、上限付き `bytearray` へオンメモリ蓄積する Worker スレッド。"""
        pcm_buf = bytearray()
        self._in_memory_pcm = pcm_buf
        if self._writer_init_event:
            self._writer_init_event.set()

        try:
            while self.is_recording or not self.q.empty():
                try:
                    data = self.q.get(timeout=0.1)
                    if data is None:
                        break
                    raw = data.tobytes()
                    remaining = self.max_in_memory_bytes - len(pcm_buf)
                    if remaining > 0:
                        if len(raw) <= remaining:
                            pcm_buf.extend(raw)
                        else:
                            # サンプル境界に合わせて上限まで格納
                            block_align = self.channels * 2
                            aligned = (remaining // block_align) * block_align
                            if aligned > 0:
                                pcm_buf.extend(raw[:aligned])
                except queue.Empty:
                    continue
                except Exception as e:
                    self.write_error = e
                    break
        finally:
            if self._is_cancelled or self.write_error is not None:
                secure_zero_bytearray(pcm_buf)
                self._in_memory_pcm = None

    def _encrypted_file_writing_thread(self, filepath: str, rec_id: str):
        """Queue から PCM データを取得し、別スレッドで約 3 秒チャンク AES-256-GCM 暗号化追記する Worker スレッド。"""
        writer: Optional[EncryptedAudioWriter] = None
        try:
            assert self.key_store is not None
            writer = EncryptedAudioWriter(
                filepath,
                env=self.env,
                key_store=self.key_store,
                sample_rate=self.sample_rate,
                channels=self.channels,
                chunk_seconds=self.chunk_seconds,
                rec_id=rec_id,
            )
            if self._writer_init_event:
                self._writer_init_event.set()
        except Exception as e:
            self.write_error = e
            if self._writer_init_event:
                self._writer_init_event.set()
            return

        try:
            while self.is_recording or not self.q.empty():
                try:
                    data = self.q.get(timeout=0.1)
                    if data is None:
                        break
                    writer.write_pcm(data.tobytes())
                except queue.Empty:
                    continue
                except Exception as e:
                    self.write_error = e
                    break
        finally:
            try:
                if writer is not None:
                    if getattr(self, "_is_cancelled", False):
                        writer.abort()
                    elif self.write_error is not None:
                        # 書き込みエラー時は is_final=1 を偽装せず安全にクローズする。
                        # 1 フレームも書けていなければ空ヘッダと DEK を即破棄し、
                        # 既にフラッシュ済みフレームがあればクラッシュ復旧対象 (INCOMPLETE_CRASH) として保全する。
                        if writer.frame_count == 0:
                            writer.abort()
                        else:
                            writer.close_without_final()
                    else:
                        target_status = getattr(self, "_target_status", RecordingStatus.UNKNOWN)
                        # .mesaenc の終端フラグは COMPLETED (正常終了) または INTERRUPTED (異常停止) の 2 値。
                        # 明示的な COMPLETED 以外（INTERRUPTED / UNKNOWN）は安全側で INTERRUPTED とする。
                        enc_status = (
                            RecordingStatus.COMPLETED
                            if target_status == RecordingStatus.COMPLETED
                            else RecordingStatus.INTERRUPTED
                        )
                        writer.close(rec_status=enc_status)
            except Exception as e:
                if not self.write_error:
                    self.write_error = e

    def _file_writing_thread(self, filepath):
        """[レガシー互換] Queue から PCM データを取得し SafeWaveWriter でファイルへ書き出す Worker スレッド"""
        writer = None
        try:
            writer = SafeWaveWriter(
                filepath,
                samplerate=self.sample_rate,
                channels=self.channels,
                sampwidth=2,  # 16-bit PCM
            )
            if self._writer_init_event:
                self._writer_init_event.set()
        except Exception as e:
            self.write_error = e
            if self._writer_init_event:
                self._writer_init_event.set()
            return

        try:
            while self.is_recording or not self.q.empty():
                try:
                    data = self.q.get(timeout=0.1)
                    if data is None:
                        break
                    writer.write_frames(data.tobytes())
                except queue.Empty:
                    continue
                except Exception as e:
                    self.write_error = e
                    break
        finally:
            try:
                if writer:
                    if self.write_error or getattr(self, "_is_cancelled", False):
                        writer.close(env=None)
                    else:
                        target_status = getattr(self, "_target_status", RecordingStatus.UNKNOWN)
                        writer.close(env=self.env, key_info=self.key_info, rec_status=target_status)
            except Exception as e:
                if not self.write_error:
                    self.write_error = e

    def find_device_index(self, device_name=None, hostapi_name=None):
        """Finds matching device index based on device_name and optional hostapi_name."""
        if not device_name:
            return None

        devices = sd.query_devices()
        apis = sd.query_hostapis()

        # 1. Exact match with hostapi
        if hostapi_name:
            for i, d in enumerate(devices):
                if d["max_input_channels"] > 0 and d["name"] == device_name:
                    cur_api = apis[d["hostapi"]]["name"]
                    if cur_api == hostapi_name:
                        return i

        # 2. Match with preferred WASAPI
        for i, d in enumerate(devices):
            if d["max_input_channels"] > 0 and d["name"] == device_name:
                cur_api = apis[d["hostapi"]]["name"]
                if "WASAPI" in cur_api.upper():
                    return i

        # 3. Fallback to any match
        for i, d in enumerate(devices):
            if d["max_input_channels"] > 0 and d["name"] == device_name:
                return i

        return None

    def start_recording(self, device_name=None, hostapi_name=None, env="TEST", key_info=None):
        if self.is_recording:
            return False

        norm_env = str(env).strip().upper()
        if norm_env in ("PRODUCTION", "PROD"):
            self.env = "PRODUCTION"
        elif norm_env == "TEST":
            self.env = "TEST"
        else:
            raise ValueError(f"無効な録音環境指定です: {env} (TEST または PRODUCTION を指定してください)")
        self.key_info = key_info

        device_index = None
        if device_name:
            try:
                sd._terminate()
                sd._initialize()
            except Exception:
                pass
            device_index = self.find_device_index(device_name, hostapi_name)
            if device_index is None:
                raise DeviceUnavailableError(f"マイク '{device_name}' がデバイス一覧に見つかりません。")

            try:
                sd.check_input_settings(
                    device=device_index,
                    channels=self.channels,
                    dtype="int16",
                    samplerate=self.sample_rate,
                )
            except Exception as e:
                raise DeviceUnavailableError(f"マイク '{device_name}' の設定確認に失敗しました: {e}")
        else:
            try:
                sd.check_input_settings(
                    channels=self.channels,
                    dtype="int16",
                    samplerate=self.sample_rate,
                )
            except Exception as e:
                raise RuntimeError(f"既定マイクが利用できません: {e}")

        self.start_time = datetime.datetime.now()
        env_tag = "PROD" if self.env == "PRODUCTION" else "TEST"
        unique_id = uuid.uuid4().hex[:8]

        self.q = queue.Queue()
        self.vu_queue = queue.Queue(maxsize=1)
        self.callback_count = 0
        self.total_frames = 0
        self.last_status = None
        self.write_error = None
        self.callback_error = None
        self.input_overflow_detected = False
        self._target_status = RecordingStatus.UNKNOWN
        self._is_cancelled = False
        self._stopping = False
        self._writer_init_event = threading.Event()
        self.filename = None
        self.end_time = None

        if self._in_memory_pcm is not None:
            secure_zero_bytearray(self._in_memory_pcm)
            self._in_memory_pcm = None

        if self.in_memory:
            self.filepath = None
            self.meta_filepath = None
            self.rec_id = None
            self.active_rec_id = None
            self.is_recording = True
            self._writer_thread = threading.Thread(
                target=self._in_memory_writing_thread, daemon=True
            )
            self._writer_thread.start()
        elif self.uses_encrypted_container:
            assert self.output_dir is not None
            self.rec_id = generate_rec_id_hex()
            self.active_rec_id = self.rec_id
            temp_filename = f"temp_recording_{env_tag}_{unique_id}{MESAENC_EXTENSION}"
            self.filepath = os.path.join(self.output_dir, temp_filename)
            self.meta_filepath = None  # .mesaenc はコンテナ自体が認証ヘッダを持つため .meta 不要
            self.is_recording = True
            self._writer_thread = threading.Thread(
                target=self._encrypted_file_writing_thread,
                args=(self.filepath, self.rec_id),
                daemon=True,
            )
            self._writer_thread.start()
        else:
            assert self.output_dir is not None
            self.rec_id = None
            self.active_rec_id = None
            temp_filename = f"temp_recording_{env_tag}_{unique_id}.wav"
            self.filepath = os.path.join(self.output_dir, temp_filename)
            self.meta_filepath = os.path.join(self.output_dir, f"temp_recording_{env_tag}_{unique_id}.meta")
            self.is_recording = True
            self._writer_thread = threading.Thread(
                target=self._file_writing_thread, args=(self.filepath,), daemon=True
            )
            self._writer_thread.start()

        # 1. ライタースレッドの初期化完了を待機
        if not self._writer_init_event.wait(timeout=3.0) or self.write_error:
            self._is_cancelled = True
            self.is_recording = False
            self.q.put(None)
            if self._writer_thread:
                self._writer_thread.join(timeout=2.0)
                self._writer_thread = None
            if self.filepath and os.path.exists(self.filepath):
                _remove_file_with_retry(self.filepath)
            if self.meta_filepath and os.path.exists(self.meta_filepath):
                _remove_file_with_retry(self.meta_filepath)
            if self.uses_encrypted_container and self.rec_id and self.key_store:
                try:
                    self.key_store.delete_key(self.rec_id)
                except Exception:
                    pass
            self.active_rec_id = None
            self.rec_id = None
            raise RuntimeError(f"録音ファイルの初期化に失敗しました: {self.write_error or 'タイムアウト'}")

        # レガシー WAV モードのみセッション開始証明 (.meta) を書き込み
        if not self.in_memory and not self.uses_encrypted_container:
            self._write_session_meta(unique_id=unique_id, env_tag=env_tag)

        self.last_callback_time = time.time()

        try:
            self._stream = sd.InputStream(
                samplerate=self.sample_rate,
                channels=self.channels,
                dtype="int16",
                device=device_index,
                callback=self._callback,
            )
            self._stream.start()
        except Exception as e:
            self._is_cancelled = True
            self.is_recording = False
            self.q.put(None)
            if self._writer_thread:
                self._writer_thread.join(timeout=2.0)
                self._writer_thread = None
            if self.filepath and os.path.exists(self.filepath):
                _remove_file_with_retry(self.filepath)
            if self.meta_filepath and os.path.exists(self.meta_filepath):
                _remove_file_with_retry(self.meta_filepath)
            if self.uses_encrypted_container and self.rec_id and self.key_store:
                try:
                    self.key_store.delete_key(self.rec_id)
                except Exception:
                    pass
            self.active_rec_id = None
            self.rec_id = None
            if self._in_memory_pcm is not None:
                secure_zero_bytearray(self._in_memory_pcm)
                self._in_memory_pcm = None
            if self._stream:
                try:
                    self._stream.close()
                except Exception:
                    pass
                self._stream = None

            if device_name:
                raise DeviceUnavailableError(f"マイク '{device_name}' のストリーム開始に失敗しました: {e}")
            else:
                raise RuntimeError(f"既定マイクのストリーム開始に失敗しました: {e}")

        _prevent_sleep(True)
        return True

    def _write_session_meta(self, unique_id: str, env_tag: str):
        """[レガシー WAV モード専用] 録音開始時に HMAC 署名済み開始証明ファイル (.meta) を作成。"""
        if not self.key_info or not isinstance(self.key_info, dict):
            return
        raw_key = self.key_info.get("hmac_key")
        raw_key_id = self.key_info.get("key_id")
        if not raw_key or not raw_key_id:
            return
        try:
            hmac_key_bytes = (
                bytes.fromhex(raw_key)
                if (isinstance(raw_key, str) and len(raw_key) == 64)
                else (raw_key.encode("utf-8") if isinstance(raw_key, str) else raw_key)
            )
            key_id_str = raw_key_id.hex() if isinstance(raw_key_id, bytes) else str(raw_key_id)
            start_iso = self.start_time.isoformat()
            sig_payload = f"MESA_REC_SESSION:{self.env}:{unique_id}:{start_iso}:{key_id_str}".encode("utf-8")
            sig_hex = hmac.new(hmac_key_bytes, sig_payload, hashlib.sha256).hexdigest()
            meta_data = {
                "version": 1,
                "env": self.env,
                "unique_id": unique_id,
                "start_time": start_iso,
                "key_id": key_id_str,
                "sig": sig_hex,
            }
            if self.meta_filepath:
                with open(self.meta_filepath, "w", encoding="utf-8") as f:
                    json.dump(meta_data, f)
        except Exception:
            pass

    def check_stream_health(self):
        if not self.is_recording:
            return True
        if self._stream is None:
            return False
        try:
            if not getattr(self._stream, "active", True):
                return False
        except Exception:
            return False
        if time.time() - self.last_callback_time > 1.5:
            return False
        return True

    def stop_recording(self, status=RecordingStatus.UNKNOWN):
        if not self.is_recording or getattr(self, "_stopping", False):
            return None

        self._stopping = True
        try:
            # 1. まず入力ストリームを停止・クローズ (コールバックからの追加データ受信を停止)
            if self._stream:
                try:
                    self._stream.stop()
                    self._stream.close()
                except Exception:
                    pass
                self._stream = None

            # 2. 録音終了状態を確定（ライタースレッドの close() 前に必ず設定）
            final_status = status
            if final_status == RecordingStatus.COMPLETED or final_status == 1:
                if self.callback_error is not None or self.input_overflow_detected or self.write_error is not None:
                    final_status = RecordingStatus.INTERRUPTED
                else:
                    final_status = RecordingStatus.COMPLETED
            elif final_status == RecordingStatus.INTERRUPTED or final_status == 2:
                final_status = RecordingStatus.INTERRUPTED
            else:
                final_status = RecordingStatus.UNKNOWN

            self._target_status = final_status

            # 3. 録画フラグ解除・スリープ抑止解除・番兵 None 投入
            self.is_recording = False
            _prevent_sleep(False)

            # 4. キューの残存データをフラッシュしライタースレッドの完了を待機
            if self._writer_thread:
                self.q.put(None)
                self._writer_thread.join(timeout=10.0)
                if self._writer_thread.is_alive():
                    raise RuntimeError("録音書き出しスレッドの終了待機がタイムアウトしました。")
                self._writer_thread = None

            # 5. 書き込みエラーの伝播
            if self.write_error:
                raise RuntimeError(f"録音データの書き込み中にエラーが発生しました: {self.write_error}")

            self.end_time = datetime.datetime.now()
            duration = (self.end_time - self.start_time).total_seconds() if self.start_time else 0.0

            # オンメモリ録音モードの戻り値（ディスク書込み一切なし）
            if self.in_memory:
                pcm_buf = self._in_memory_pcm
                self._in_memory_pcm = None
                return {
                    "filepath": None,
                    "filename": None,
                    "pcm_buffer": pcm_buf if pcm_buf is not None else bytearray(),
                    "sample_rate": self.sample_rate,
                    "channels": self.channels,
                    "start_time": self.start_time,
                    "end_time": self.end_time,
                    "duration": duration,
                    "callback_count": self.callback_count,
                    "total_frames": self.total_frames,
                    "last_status": self.last_status,
                    "status": self._target_status,
                    "in_memory": True,
                }

            # 6. ファイルの存在確認
            if not self.filepath or not os.path.exists(self.filepath) or os.path.getsize(self.filepath) == 0:
                raise RuntimeError("録音ファイルが空であるか、正しく保存されませんでした。")

            # 正規のファイル名に確定（リネーム成功時のみ filename を新名に更新）
            start_str = (
                self.start_time.strftime("%Y%m%d_%H%M%S")
                if self.start_time
                else self.end_time.strftime("%Y%m%d_%H%M%S")
            )
            end_str = self.end_time.strftime("%Y%m%d_%H%M%S")
            unique_id = uuid.uuid4().hex[:8]
            env_tag = "PROD" if self.env == "PRODUCTION" else "TEST"
            ext = MESAENC_EXTENSION if self.uses_encrypted_container else ".wav"
            candidate_filename = f"{start_str}-{end_str}_{env_tag}_{unique_id}{ext}"

            assert self.output_dir is not None
            final_filepath = os.path.join(self.output_dir, candidate_filename)
            if self.filepath and os.path.exists(self.filepath):
                try:
                    os.rename(self.filepath, final_filepath)
                    self.filepath = final_filepath
                    self.filename = candidate_filename
                except Exception:
                    self.filename = os.path.basename(self.filepath)
                    try:
                        from app_logger import setup_logger
                        setup_logger().warning("[RECORDER_RENAME_FAILED] category=FILE_IO")
                    except Exception:
                        pass
            else:
                self.filename = os.path.basename(self.filepath) if self.filepath else None

            # レガシー WAV モードの正常確定時はセッション開始証明 (.meta) を削除
            if self.meta_filepath and os.path.exists(self.meta_filepath):
                _remove_file_with_retry(self.meta_filepath)
                self.meta_filepath = None

            recorded_rec_id = self.rec_id
            effective_status = (
                RecordingStatus.COMPLETED
                if (self.uses_encrypted_container and self._target_status == RecordingStatus.COMPLETED)
                else (
                    RecordingStatus.INTERRUPTED
                    if self.uses_encrypted_container
                    else self._target_status
                )
            )
            self.active_rec_id = None

            return {
                "filepath": self.filepath,
                "filename": self.filename,
                "rec_id": recorded_rec_id,
                "encrypted": self.uses_encrypted_container,
                "start_time": self.start_time,
                "end_time": self.end_time,
                "duration": duration,
                "callback_count": self.callback_count,
                "total_frames": self.total_frames,
                "last_status": self.last_status,
                "status": effective_status,
            }
        finally:
            self.active_rec_id = None
            self._stopping = False

    def cancel_recording(self):
        """
        録音を中止し、未確定の一時ファイル・DEK・オンメモリバッファを即座に破棄・削除する。
        正規ファイルへのリネームを行わず、端末内に個人情報やゴミファイルを残さない。
        """
        if not self.is_recording:
            if self._in_memory_pcm is not None:
                secure_zero_bytearray(self._in_memory_pcm)
                self._in_memory_pcm = None
            return

        self._is_cancelled = True
        self.is_recording = False
        _prevent_sleep(False)

        # 1. まず入力ストリームを停止・クローズ
        if self._stream:
            try:
                self._stream.stop()
                self._stream.close()
            except Exception:
                pass
            self._stream = None

        # 2. キューの残存データをフラッシュしライタースレッドの完了を待機
        if self._writer_thread:
            try:
                self.q.put(None)
                self._writer_thread.join(timeout=3.0)
            except Exception:
                pass
            self._writer_thread = None

        # 3. オンメモリバッファをゼロ埋め解放
        if self._in_memory_pcm is not None:
            secure_zero_bytearray(self._in_memory_pcm)
            self._in_memory_pcm = None

        # 4. 未確定の一時ファイルをディスクから安全に完全削除（短時間リトライ付き）
        if self.filepath and os.path.exists(self.filepath):
            if not _remove_file_with_retry(self.filepath):
                try:
                    from app_logger import setup_logger
                    setup_logger().warning("[RECORDER_CANCEL_FAILED] category=FILE_IO")
                except Exception:
                    pass
        self.filepath = None

        # 5. 暗号化モードで DEK が残存していれば確実に破棄（writer.abort() 後の保険）
        if self.uses_encrypted_container and self.rec_id and self.key_store:
            try:
                self.key_store.delete_key(self.rec_id)
            except Exception:
                pass
        self.rec_id = None
        self.active_rec_id = None

        if self.meta_filepath and os.path.exists(self.meta_filepath):
            _remove_file_with_retry(self.meta_filepath)
        self.meta_filepath = None

        self.filename = None
        self.start_time = None
        self.end_time = None
        self.write_error = None
        self.callback_error = None
        self.input_overflow_detected = False
        self._target_status = RecordingStatus.UNKNOWN
        self._is_cancelled = False
        self._stopping = False
