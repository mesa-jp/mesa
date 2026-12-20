"""
MeSA AudioRecorder モジュール (完全寛容型ライセンス版 / Python 3.14)
sounddevice + NumPy 2.5.4 + SafeWaveWriter (標準ライブラリ) による安全な録音モジュール

【特徴】
1. LGPL 排除：soundfile / libsndfile を完全排除し、SafeWaveWriter を採用。
2. 非ブロッキング VU キュー：PortAudio コールバック内で drop-oldest パターン (maxsize=1) を適用。
3. 高信頼スレッド設計：録音入力スレッドとディスク書き出しスレッドの安全な分離と確実な停止。
4. 省電力抑止：録音中は Windows のスリープ（クラムシェル含む）を抑止。
"""

import queue
import threading
import uuid
import datetime
import os
import time
import sys
import json
import hmac
import hashlib
import numpy as np
import atexit
import sounddevice as sd
from safe_wave_writer import SafeWaveWriter, RecordingStatus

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
    def __init__(self, output_dir, sample_rate=16000, channels=1):
        self.output_dir = output_dir
        self.sample_rate = sample_rate
        self.channels = channels
        self.is_recording = False
        self.q = queue.Queue()
        self.vu_queue = queue.Queue(maxsize=1)

        self.start_time = None
        self.end_time = None
        self.filename = None
        self.filepath = None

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

        if not os.path.exists(self.output_dir):
            os.makedirs(self.output_dir, exist_ok=True)

    def __del__(self):
        try:
            if getattr(self, "is_recording", False):
                self.stop_recording()
        except Exception:
            pass

    def _callback(self, indata, frames, time_info, status):
        """PortAudio の高優先度リアルタイムスレッドから呼び出されるコールバック"""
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

    def _file_writing_thread(self, filepath):
        """Queue から PCM データを取得し SafeWaveWriter でファイルへ書き出す Worker スレッド"""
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
                    # data is np.int16 array -> tobytes()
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
        temp_filename = f"temp_recording_{env_tag}_{unique_id}.wav"
        self.filepath = os.path.join(self.output_dir, temp_filename)
        self.meta_filepath = os.path.join(self.output_dir, f"temp_recording_{env_tag}_{unique_id}.meta")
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
        self.is_recording = True

        # 1. ライタースレッドを初期化し、ファイル作成成功を待機
        self._writer_thread = threading.Thread(
            target=self._file_writing_thread, args=(self.filepath,), daemon=True
        )
        self._writer_thread.start()

        if not self._writer_init_event.wait(timeout=3.0) or self.write_error:
            self.is_recording = False
            self.q.put(None)
            if self._writer_thread:
                self._writer_thread.join(timeout=2.0)
                self._writer_thread = None
            if self.filepath and os.path.exists(self.filepath):
                try:
                    os.remove(self.filepath)
                except Exception:
                    pass
            if hasattr(self, "meta_filepath") and self.meta_filepath and os.path.exists(self.meta_filepath):
                try:
                    os.remove(self.meta_filepath)
                except Exception:
                    pass
            raise RuntimeError(f"録音ファイルの初期化に失敗しました: {self.write_error or 'タイムアウト'}")

        # セッション開始証明 (.meta) を書き込み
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
            self.is_recording = False
            self.q.put(None)
            if self._writer_thread:
                self._writer_thread.join(timeout=2.0)
                self._writer_thread = None
            if self.filepath and os.path.exists(self.filepath):
                try:
                    os.remove(self.filepath)
                except Exception:
                    pass
            if hasattr(self, "meta_filepath") and self.meta_filepath and os.path.exists(self.meta_filepath):
                try:
                    os.remove(self.meta_filepath)
                except Exception:
                    pass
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
        """
        録音開始時に、MeSA の秘密鍵で暗号署名した開始証明ファイル (.meta) を作成。
        不慮のクラッシュ発生時でも、次回起動時に正規の MeSA 録音であると証明し、
        安全に VERIFIED_PROD への自動復元・昇格を可能にする。
        """
        if not self.key_info or not isinstance(self.key_info, dict):
            return
        raw_key = self.key_info.get("hmac_key")
        raw_key_id = self.key_info.get("key_id")
        if not raw_key or not raw_key_id:
            return
        try:
            hmac_key_bytes = (
                bytes.fromhex(raw_key) if (isinstance(raw_key, str) and len(raw_key) == 64) else (raw_key.encode("utf-8") if isinstance(raw_key, str) else raw_key)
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
            if hasattr(self, "meta_filepath") and self.meta_filepath:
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

            # 6. ファイルの存在確認
            if not self.filepath or not os.path.exists(self.filepath) or os.path.getsize(self.filepath) == 0:
                raise RuntimeError("録音ファイルが空であるか、正しく保存されませんでした。")

            self.end_time = datetime.datetime.now()

            # 正規のファイル名に確定（リネーム成功時のみ filename を新名に更新）
            start_str = (
                self.start_time.strftime("%Y%m%d_%H%M%S")
                if self.start_time
                else self.end_time.strftime("%Y%m%d_%H%M%S")
            )
            end_str = self.end_time.strftime("%Y%m%d_%H%M%S")
            unique_id = uuid.uuid4().hex[:8]
            env_tag = "PROD" if self.env == "PRODUCTION" else "TEST"
            candidate_filename = f"{start_str}-{end_str}_{env_tag}_{unique_id}.wav"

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

            duration = (self.end_time - self.start_time).total_seconds() if self.start_time else 0.0

            # 正常確定時はセッション開始証明 (.meta) を削除
            if hasattr(self, "meta_filepath") and self.meta_filepath and os.path.exists(self.meta_filepath):
                _remove_file_with_retry(self.meta_filepath)
                self.meta_filepath = None

            return {
                "filepath": self.filepath,
                "filename": self.filename,
                "start_time": self.start_time,
                "end_time": self.end_time,
                "duration": duration,
                "callback_count": self.callback_count,
                "total_frames": self.total_frames,
                "last_status": self.last_status,
                "status": self._target_status,
            }
        finally:
            self._stopping = False

    def cancel_recording(self):
        """
        録音を中止し、未確定の一時ファイルを即座に破棄・削除する。
        正規WAVへのリネームを行わず、端末内に個人情報やゴミファイルを残さない。
        """
        if not self.is_recording:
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

        # 3. 未確定の一時ファイルをディスクから安全に完全削除（短時間リトライ付き）
        if self.filepath and os.path.exists(self.filepath):
            if not _remove_file_with_retry(self.filepath):
                try:
                    from app_logger import setup_logger
                    setup_logger().warning("[RECORDER_CANCEL_FAILED] category=FILE_IO")
                except Exception:
                    pass
            self.filepath = None

        if hasattr(self, "meta_filepath") and self.meta_filepath and os.path.exists(self.meta_filepath):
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

