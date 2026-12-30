"""発話番号 `[#n]` とクリック可能タイムスタンプ `[MM:SS]\\t本文` の相互変換・除去モジュール（Step 2B / 2D）。

【設計方針】
1. ズレない紐づけ（Hallucination 耐性）:
   - AmiVoice 応答の単語単位 `starttime` (ms) から生成した発話セグメントへ `[#1]`, `[#2]`, ... を付与し、
     LLM（Amazon Bedrock）には発話番号のみを出力させる。
   - アプリ側で有効な発話番号だけを `[MM:SS]\\t本文`（左揃えハンギングインデント＋1px 縦罫線オーバーレイ対応形式）へ変換する。
   - 存在しない番号（例：`[#999]`）や時刻欠損セグメントへの参照は無害に除去し、誤時刻 `[00:00]` へ化けさせない。
2. LLM 出力の揺らぎ耐性（Fail-Safe）:
   - 複数番号（`[#3][#5]`, `[#3, #5]`, `[#3-#5]`, 全角 `［＃3］` 等）は最初の有効な番号を採用し、残りを除去する。
   - まれに行末や文中に `[#3]` が付いた場合も、行頭の `[MM:SS]\\t本文` へ安全に正規化する。
   - `S)` / `O)` / `A)` / `P)` 見出し行・`＃プロブレム：` 行・`【診察時間】` 行・空行にはタイムスタンプを付けない。
3. カルテ転記時の安全な自動除去:
   - `strip_timestamps_for_clipboard()` は行頭の `[MM:SS]\\t`（手編集でタブが半角スペース等に変わった行や
     旧 `[MM:SS] | \\t` 形式、60 分超の `[105:09]` 形式を含む）のみを確実に除去し、
     本文中の医療時刻（例：`10:30` に内服、`[10:30]`）や通常の角括弧には一切触れない。
"""

from __future__ import annotations

from dataclasses import dataclass
import re
from typing import Sequence

from providers.base import UtteranceSegment

# `[#3]`, `[#3, #5]`, `[#3-#5]`, `[#3、#5]`, 全角 `［＃3］` などの発話参照トークン
_RE_REF_BRACKET = re.compile(
    r"[\[\［]\s*[#＃]\s*\d+(?:\s*[,、\-〜~・/]\s*[#＃]?\s*\d+)*\s*[\]\］]"
)
_RE_REF_DIGITS = re.compile(r"\d+")

# タイムスタンプを付与しない見出し行・ヘッダ行パターン
_RE_NO_TIMESTAMP_LINE = re.compile(
    r"^(?:"
    r"[SOAP]\s*[)）:：]\s*$"
    r"|[#＃]\s*[^:：]+[:：]\s*$"
    r"|【診察時間】.*$"
    r")$"
)

# クリップボードコピー時に除去する行頭タイムスタンプ接頭辞
# - 2〜3桁以上の分（00:00 〜 99:59 〜 120:00）に対応
# - `[MM:SS]\t`（現行）、手編集でタブがスペースになった `[MM:SS] `、および旧 `[MM:SS] | \t` を吸収
# - 行頭かつ直後にタブ／空白または `|` がある場合のみ対象とし、本文中の `10:30`・`[10:30]` や `[10:30]時点` には触れない
_RE_CLIPBOARD_TS_PREFIX = re.compile(r"^[ \t]*\[\d{2,}:\d{2}\](?:[ \t]*\|[ \t]*|[ \t]+)")

# タイムスタンプ表示行の検出・抽出（Step 2D UI 側でも再利用可能）
RE_DISPLAY_TS_LINE = re.compile(r"^(\[\d{2,}:\d{2}\])\t")


@dataclass(frozen=True)
class TimestampMappingResult:
    """LLM 出力の発話番号 `[#n]` を左揃えタイムスタンプ表示へ変換した結果。"""

    display_text: str
    timestamp_map: dict[str, float]
    mapped_line_count: int
    dropped_invalid_refs: int


def format_ms_to_timestamp(start_ms: int) -> str:
    """ミリ秒を `[MM:SS]` 形式へ変換する（60 分以上は `[60:00]`・`[105:09]` のように分をそのまま表示）。"""
    safe_ms = max(0, int(start_ms))
    total_sec = safe_ms // 1000
    minutes, seconds = divmod(total_sec, 60)
    return f"[{minutes:02d}:{seconds:02d}]"


def has_usable_timestamps(segments: Sequence[UtteranceSegment]) -> bool:
    """有効な `start_ms`（0 以上の整数）を持つ発話セグメントが 1 件以上あるかを返す。"""
    for seg in segments:
        if (
            isinstance(seg.start_ms, int)
            and not isinstance(seg.start_ms, bool)
            and seg.start_ms >= 0
            and (seg.text or "").strip()
        ):
            return True
    return False


def format_numbered_transcript(
    segments: Sequence[UtteranceSegment],
    *,
    include_speakers: bool = True,
) -> str:
    """発話セグメント列を LLM 入力用の `[#1][speaker0] ...`（または `[#1] ...`）形式へ整形する。"""
    lines: list[str] = []
    for seg in segments:
        body = (seg.text or "").strip()
        if not body:
            continue
        if include_speakers and (seg.speaker or "").strip():
            lines.append(f"[#{seg.index}][{seg.speaker.strip()}] {body}")
        else:
            lines.append(f"[#{seg.index}] {body}")
    return "\n".join(lines).strip()


def build_timestamp_prompt_instruction() -> str:
    """AmiVoice＋Bedrock かつ音声一時保持時のみ `<system_policy>` へ追記する発話番号出力指示。"""
    return (
        "【根拠発話番号の付与ルール（聞き直し支援用）】\n"
        "・<transcript> の各行先頭に付いている [#1] [#2] などの番号は発話番号である。\n"
        "・SOAP の各項目・箇条書き行（および（不明瞭部分あり要確認）を含む行）の行頭には、"
        "その内容の根拠となる最も代表的な発話番号を 1 つだけ `[#番号] ` の形式で付与すること"
        "（例：`[#3] 昨夜から38.2℃の発熱あり`、`[#5] - 咳と痰が続く（不明瞭部分あり要確認）`）。\n"
        "・S) / O) / A) / P) のセクション見出し行、＃プロブレム名：のような見出し行、および空行には発話番号を付けないこと。\n"
        "・複数の発話にまたがる項目でも番号は最も重要な最初の 1 つだけを選び、存在しない番号は絶対に出力しないこと。\n"
        "・この発話番号の付与は聞き直し位置の紐づけ専用であり、事実忠実性・推測禁止・実名排除などの絶対遵守事項を一切緩めないこと。\n"
    )


def _clean_body_after_ref_removal(raw_line: str) -> str:
    """発話参照 `[#n]` を取り除いた後の余分な空白を自然に整える。"""
    without_refs = _RE_REF_BRACKET.sub("", raw_line)
    # 箇条書き記号の直後に連続スペースが残った場合を 1 つへ正規化
    cleaned = re.sub(r"[ \t]{2,}", " ", without_refs)
    # 行末の不要スペースおよび句読点直前の不自然な半角スペースを整理
    cleaned = re.sub(r" +([。、.,!?！？）)])", r"\1", cleaned)
    return cleaned.strip()


def map_utterance_refs_to_timestamps(
    soap_text: str,
    segments: Sequence[UtteranceSegment],
) -> TimestampMappingResult:
    """LLM 出力中の `[#n]` 発話番号を、左揃え `[MM:SS] | \\t本文` 形式へ安全に変換する。

    - 同一行に複数参照（`[#3][#5]`, `[#3, #5]` 等）がある場合は最初の有効番号のみ採用し残りは除去。
    - 存在しない番号や `start_ms=None` のセグメント参照は無害に除去（`dropped_invalid_refs` に計上）。
    - 行末・文中に `[#3]` が付いた場合も、有効番号なら行頭の `[MM:SS] | \\t本文` へ正規化する。
    - `S)` / `O)` / `A)` / `P)` 等の見出し行や空行にはタイムスタンプを付与しない。
    """
    if not soap_text:
        return TimestampMappingResult(
            display_text="",
            timestamp_map={},
            mapped_line_count=0,
            dropped_invalid_refs=0,
        )

    valid_ms_by_index: dict[int, int] = {}
    for seg in segments:
        if (
            isinstance(seg.index, int)
            and seg.index >= 1
            and isinstance(seg.start_ms, int)
            and not isinstance(seg.start_ms, bool)
            and seg.start_ms >= 0
        ):
            valid_ms_by_index[seg.index] = seg.start_ms

    timestamp_map: dict[str, float] = {}
    out_lines: list[str] = []
    mapped_line_count = 0
    dropped_invalid_refs = 0

    for raw_line in soap_text.splitlines():
        ref_matches = list(_RE_REF_BRACKET.finditer(raw_line))
        if not ref_matches:
            out_lines.append(raw_line)
            continue

        # 行内の全 `[#...]` から番号を出現順に抽出し、最初の有効番号と無効件数を判定
        chosen_ms: int | None = None
        for m in ref_matches:
            nums = [int(d) for d in _RE_REF_DIGITS.findall(m.group(0))]
            for num in nums:
                if num in valid_ms_by_index:
                    if chosen_ms is None:
                        chosen_ms = valid_ms_by_index[num]
                else:
                    dropped_invalid_refs += 1

        cleaned_body = _clean_body_after_ref_removal(raw_line)
        if not cleaned_body:
            out_lines.append("")
            continue

        # 見出し行（S)/O)/A)/P) 等）はタイムスタンプを付けず綺麗に保つ
        if _RE_NO_TIMESTAMP_LINE.match(cleaned_body):
            out_lines.append(cleaned_body)
            continue

        if chosen_ms is None:
            out_lines.append(cleaned_body)
            continue

        ts_label = format_ms_to_timestamp(chosen_ms)
        sec_val = round(chosen_ms / 1000.0, 3)
        if ts_label not in timestamp_map or sec_val < timestamp_map[ts_label]:
            timestamp_map[ts_label] = sec_val

        out_lines.append(f"{ts_label}\t{cleaned_body}")
        mapped_line_count += 1

    return TimestampMappingResult(
        display_text="\n".join(out_lines),
        timestamp_map=timestamp_map,
        mapped_line_count=mapped_line_count,
        dropped_invalid_refs=dropped_invalid_refs,
    )


def strip_timestamps_for_clipboard(text: str) -> str:
    """カルテ貼り付け用に、各行先頭の `[MM:SS]\\t` タイムスタンプ接頭辞のみを安全に除去する。

    本文中の医療時刻（例：`10:30 に服用`、`[10:30]`）や通常の角括弧（例：`[診察時間: 約7分]`）
    には一切触れない。
    """
    if not text:
        return ""
    lines = text.split("\n")
    stripped = [_RE_CLIPBOARD_TS_PREFIX.sub("", line) for line in lines]
    return "\n".join(stripped)
