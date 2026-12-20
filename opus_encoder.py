"""
MeSA OpusEncoder モジュール (完全寛容型 / 非LGPL / Python 3.14)
libopusenc (BSD-3-Clause) + ctypes + Python 標準ライブラリ (wave) による安全な Ogg Opus エンコーダー

【特徴】
1. LGPL 排除：soundfile / libsndfile を一切使用せず、BSD-3-Clause の libopusenc / opus / libogg を直接利用。
2. 入力ファイル不変性：入力 WAV ファイルは読み取り専用として扱い、変更・上書き・削除を絶対に行わない。
3. エラー時自動クリーンアップ：変換失敗時や異常終了時、不完全な一時 Opus ファイルを自動削除。
"""

import os
import sys
import time
import wave
import ctypes

# DLL ディレクトリの探索と登録
_CURRENT_DIR = os.path.dirname(os.path.abspath(__file__))

_BASE_DIRS = []
if getattr(sys, "frozen", False):
    if hasattr(sys, "_MEIPASS"):
        _BASE_DIRS.append(sys._MEIPASS)
    _BASE_DIRS.append(os.path.dirname(sys.executable))
_BASE_DIRS.append(_CURRENT_DIR)

_POSSIBLE_DLL_DIRS = []
for _b in _BASE_DIRS:
    _POSSIBLE_DLL_DIRS.append(os.path.join(_b, "lib"))
    _POSSIBLE_DLL_DIRS.append(_b)

DLL_DIR = None
for candidate in _POSSIBLE_DLL_DIRS:
    if os.path.exists(os.path.join(candidate, "opusenc.dll")):
        DLL_DIR = candidate
        break

_DLL_DIR_HANDLE = None
if DLL_DIR and hasattr(os, "add_dll_directory"):
    try:
        # GC による DLL 検索パス解除を防ぐためハンドルをモジュール変数に保持
        _DLL_DIR_HANDLE = os.add_dll_directory(DLL_DIR)
    except Exception:
        pass

# ライブラリのロード
if DLL_DIR:
    libogg = ctypes.CDLL(os.path.join(DLL_DIR, "libogg.dll"))
    libopus = ctypes.CDLL(os.path.join(DLL_DIR, "opus.dll"))
    libopusenc = ctypes.CDLL(os.path.join(DLL_DIR, "opusenc.dll"))
else:
    # システム PATH からのロードを試行
    libogg = ctypes.CDLL("libogg.dll")
    libopus = ctypes.CDLL("opus.dll")
    libopusenc = ctypes.CDLL("opusenc.dll")


class OpeComments(ctypes.Structure):
    pass


class OpeEncoder(ctypes.Structure):
    pass


OpeComments_p = ctypes.POINTER(OpeComments)
OpeEncoder_p = ctypes.POINTER(OpeEncoder)

libopusenc.ope_comments_create.restype = OpeComments_p
libopusenc.ope_comments_create.argtypes = []

libopusenc.ope_comments_add.restype = ctypes.c_int
libopusenc.ope_comments_add.argtypes = [OpeComments_p, ctypes.c_char_p, ctypes.c_char_p]

libopusenc.ope_comments_destroy.restype = None
libopusenc.ope_comments_destroy.argtypes = [OpeComments_p]

libopusenc.ope_encoder_create_file.restype = OpeEncoder_p
libopusenc.ope_encoder_create_file.argtypes = [
    ctypes.c_char_p,
    OpeComments_p,
    ctypes.c_int32,
    ctypes.c_int,
    ctypes.c_int,
    ctypes.POINTER(ctypes.c_int),
]

libopusenc.ope_encoder_write.restype = ctypes.c_int
libopusenc.ope_encoder_write.argtypes = [
    OpeEncoder_p,
    ctypes.POINTER(ctypes.c_short),
    ctypes.c_int,
]

libopusenc.ope_encoder_drain.restype = ctypes.c_int
libopusenc.ope_encoder_drain.argtypes = [OpeEncoder_p]

libopusenc.ope_encoder_destroy.restype = None
libopusenc.ope_encoder_destroy.argtypes = [OpeEncoder_p]

libopusenc.ope_strerror.restype = ctypes.c_char_p
libopusenc.ope_strerror.argtypes = [ctypes.c_int]


def encode_pcm_to_opus_safe(
    raw_pcm: bytes,
    framerate: int,
    channels: int,
    opus_path: str,
) -> int:
    """
    検証済みの 16-bit PCM 生バイト列をディスクを介さず直接 libopusenc 経由で Ogg Opus に変換。
    TOCTOU (Time-of-Check to Time-of-Use) 攻撃を構造的に排除する。

    戻り値:
        生成された Ogg Opus ファイルのバイト数
    """
    if channels not in (1, 2):
        raise ValueError(f"モノラル (1) またはステレオ (2) のみサポートされています（現在: {channels} ch）")
    if framerate not in (8000, 12000, 16000, 24000, 48000):
        raise ValueError(f"Opus エンコーダーがサポートしないサンプリングレートです: {framerate} Hz")

    # 1サンプルあたり2バイト (16-bit)
    if len(raw_pcm) == 0:
        raise ValueError("PCM データが空です (0 バイト)")
    bytes_per_sample = 2
    frame_size_bytes = channels * bytes_per_sample
    if len(raw_pcm) % frame_size_bytes != 0:
        raise ValueError(f"PCM バイト長 ({len(raw_pcm)}) がフレーム境界 ({frame_size_bytes} バイト) の倍数ではありません")

    nframes = len(raw_pcm) // frame_size_bytes

    out_dir = os.path.dirname(os.path.abspath(opus_path))
    if not os.path.exists(out_dir):
        os.makedirs(out_dir, exist_ok=True)

    comments = libopusenc.ope_comments_create()
    if not comments:
        raise RuntimeError("libopusenc comments オブジェクトの作成に失敗しました")
    libopusenc.ope_comments_add(comments, b"ENCODER", b"MeSA-Permissive-Audio")

    err = ctypes.c_int(0)
    enc = libopusenc.ope_encoder_create_file(
        opus_path.encode("utf-8"),
        comments,
        framerate,
        channels,
        0,  # mapping family 0 (mono/stereo)
        ctypes.byref(err),
    )
    if not enc or err.value != 0:
        raw_err_msg = libopusenc.ope_strerror(err.value)
        err_msg = (
            raw_err_msg.decode("utf-8", errors="replace")
            if raw_err_msg
            else "Unknown error"
        )
        libopusenc.ope_comments_destroy(comments)
        raise RuntimeError(f"libopusenc 初期化失敗 (コード {err.value}): {err_msg}")

    succeeded = False
    try:
        total_samples = nframes * channels
        pcm_array = (ctypes.c_short * total_samples).from_buffer_copy(raw_pcm)
        res = libopusenc.ope_encoder_write(enc, pcm_array, nframes)
        if res != 0:
            raise RuntimeError(f"ope_encoder_write エラー: コード {res}")
        drain_res = libopusenc.ope_encoder_drain(enc)
        if drain_res != 0:
            raise RuntimeError(f"ope_encoder_drain エラー: コード {drain_res}")
        succeeded = True
    finally:
        # Windows ではファイルハンドル解放後に削除する必要があるため先に destroy する
        libopusenc.ope_encoder_destroy(enc)
        libopusenc.ope_comments_destroy(comments)
        if not succeeded and os.path.exists(opus_path):
            for attempt in range(5):
                try:
                    os.remove(opus_path)
                    break
                except FileNotFoundError:
                    break
                except OSError:
                    if attempt < 4:
                        time.sleep(0.03 + 0.02 * attempt)

    return os.path.getsize(opus_path)


def encode_wav_to_opus_safe(wav_path: str, opus_path: str) -> int:
    """
    16-bit PCM WAV を libopusenc 経由で安全に Ogg Opus に変換する。

    【安全保証】
    - 入力 WAV ファイルは一切変更・上書き・削除しない。
    - 出力先ディレクトリが存在しない場合は自動作成する。
    - 変換途中でエラーが発生した場合、作成途中の不完全な出力ファイルを確実に削除する。

    戻り値:
        生成された Ogg Opus ファイルのバイト数
    """
    if not os.path.exists(wav_path):
        raise FileNotFoundError(f"入力 WAV ファイルが見つかりません: {wav_path}")

    # 標準 wave モジュールで安全にヘッダーと PCM データを読み取り
    with wave.open(wav_path, "rb") as wf:
        channels = wf.getnchannels()
        sampwidth = wf.getsampwidth()
        framerate = wf.getframerate()
        nframes = wf.getnframes()

        if sampwidth != 2:
            raise ValueError(f"16-bit PCM WAV のみサポートされています（現在: {sampwidth * 8} bits）")

        raw_pcm = wf.readframes(nframes)

    return encode_pcm_to_opus_safe(
        raw_pcm=raw_pcm,
        framerate=framerate,
        channels=channels,
        opus_path=opus_path,
    )
