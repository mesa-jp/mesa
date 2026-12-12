"""
MeSA (Medical SOAP Assistant) - 全メッセージボックス・モーダル確認ギャラリー
フォント拡大（Yu Gothic UI 14pt太字 / 13pt本文）に伴うレイアウト崩れ・文字溢れを
実環境で安全かつ網羅的に検証するための専用プレビューツール。

【特徴】
1. 既存の製品コード・設定・ログを一切破壊・変更しない完全独立ツール。
2. 新規外部ライブラリ導入ゼロ（標準ライブラリ + CustomTkinter のみ）。
3. 全ダイアログに管理番号、呼び出し元ファイル名、記述行番号、本文文字数を明記。
4. 「文字数が多い順（ワースト順）」タブにより、文字詰め込みリスクの高いダイアログを集中確認可能。
5. 「連続確認モード」により、ボタンを1回ずつ探さずともスライドショーのように次々と流し見可能。
6. ctk_messagebox.py のフォントサイズ変更が即座に全ダイアログのプレビューに反映されます。
"""

import os
import sys
import tkinter as tk
import customtkinter as ctk

# リポジトリルートを sys.path に追加
_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

import ctk_messagebox

# 全メッセージボックスおよび個別モーダルのカタログデータ
# 各エントリ: (id, file, line, category, icon_type, dialog_type, title, message, yes_text, no_text, ok_text, trigger)
# -*- coding: utf-8 -*-
"""Generate full 94 items catalog for scratch/preview_dialogs_gallery.py"""

DIALOG_CATALOG = [
    # ----------------------------------------------------
    # 1. メイン画面 (録音事前検査) - 12件 (重複統合済)
    # ----------------------------------------------------
    {
        "id": 1,
        "file": "main.py",
        "line": 1672,
        "category": "1. メイン画面 (録音事前検査)",
        "icon": "error",
        "type": "ok",
        "title": "録音開始エラー (設定ファイル異常)",
        "message": "接続設定ファイル (profiles.dat) が見つかりません。\n\n「AI接続設定」画面を開き、設定を修復または作成してください。",
        "trigger": "録音開始時: profiles.dat 不在・破損検知",
    },
    {
        "id": 2,
        "file": "main.py",
        "line": 1681,
        "category": "1. メイン画面 (録音事前検査)",
        "icon": "error",
        "type": "ok",
        "title": "録音開始エラー (接続環境未設定)",
        "message": "現在の接続環境（テストまたは本番）が特定できません。\nプロファイルが選択されていないか、設定に問題があります。\n\n「AI接続設定」画面で接続先プロファイルを選択してください。",
        "trigger": "録音開始時: TEST/PROD 判定不能",
    },
    {
        "id": 3,
        "file": "main.py",
        "line": 1692,
        "category": "1. メイン画面 (録音事前検査)",
        "icon": "error",
        "type": "ok",
        "title": "録音開始エラー (アクティブプロファイル未選択)",
        "message": "アクティブな AI 接続プロファイルが選択されていません。\n\n「AI接続設定」画面を開き、使用するプロファイルを有効化してください。",
        "trigger": "録音開始時: アクティブプロファイル不在",
    },
    {
        "id": 4,
        "file": "main.py",
        "line": 1701,
        "category": "1. メイン画面 (録音事前検査)",
        "icon": "error",
        "type": "ok",
        "title": "録音開始エラー (環境不整合)",
        "message": "選択されたプロファイルの環境（本番）と、現在のシステム環境（テスト）が一致しません。\n\n「AI接続設定」画面で設定を確認してください。",
        "trigger": "録音開始時: プロファイル環境とシステム環境の不一致",
    },
    {
        "id": 5,
        "file": "main.py",
        "line": 1719,
        "category": "1. メイン画面 (録音事前検査)",
        "icon": "error",
        "type": "ok",
        "title": "録音開始エラー (鍵管理障害)",
        "message": "音声署名鍵が利用できないため、録音を開始できません。\nステータス: NO_KEY\n\n鍵が未初期化、消失、または資格情報マネージャーにアクセス障害が発生しています。\n安全のため新規録音はテスト・本番の両環境ともにブロックされています。",
        "trigger": "録音開始時: DPAPI/Keyring 署名鍵の欠落・異常",
    },
    {
        "id": 6,
        "file": "main.py",
        "line": 1732,
        "category": "1. メイン画面 (録音事前検査)",
        "icon": "error",
        "type": "ok",
        "title": "録音開始エラー (本番環境設定不正)",
        "message": "本番環境では Vertex AI のみが許可されています。\n現在のプロバイダー: google_ai_studio\n\n「AI接続設定」画面でプロバイダーを Vertex AI に変更してください。",
        "trigger": "録音開始時: 本番プロファイルが Vertex AI 以外",
    },
    {
        "id": 7,
        "file": "main.py",
        "line": 1742,
        "category": "1. メイン画面 (録音事前検査)",
        "icon": "error",
        "type": "ok",
        "title": "録音開始エラー (本番環境認証設定不正)",
        "message": "本番環境では ADC 認証のみが許可されています。\n現在の認証方式: api_key",
        "trigger": "録音開始時: 本番プロファイルで ADC 以外を指定",
    },
    {
        "id": 8,
        "file": "main.py",
        "line": 1751,
        "category": "1. メイン画面 (録音事前検査)",
        "icon": "error",
        "type": "ok",
        "title": "録音開始エラー (リージョン制限違反)",
        "message": "本番環境のリージョンは国内のみ許可されています。\n\n国内リージョン：asia-northeast1：東京、asia-northeast2：大阪\n現在の設定値: us-central1",
        "trigger": "録音開始時: 本番リージョンが国内以外",
    },
    {
        "id": 9,
        "file": "main.py",
        "line": 1760,
        "category": "1. メイン画面 (録音事前検査)",
        "icon": "error",
        "type": "ok",
        "title": "録音開始エラー (プロジェクトID未設定)",
        "message": "Vertex AI では Google Cloud プロジェクトID の設定が必須です。\n\n「AI接続設定」画面でプロジェクトIDを入力してください。",
        "trigger": "録音開始時: Vertex AI で Google Cloud プロジェクトID が空",
    },
    {
        "id": 10,
        "file": "main.py",
        "line": 1769,
        "category": "1. メイン画面 (録音事前検査)",
        "icon": "error",
        "type": "ok",
        "title": "録音開始エラー (モデル未設定)",
        "message": "AI モデル名が設定されていません。\n\n「AI接続設定」画面でモデルを選択または入力してください。",
        "trigger": "録音開始時: AI モデル名が空",
    },
    {
        "id": 11,
        "file": "main.py",
        "line": 1787,
        "category": "1. メイン画面 (録音事前検査)",
        "icon": "error",
        "type": "ok",
        "title": "録音開始エラー (ADC資格情報欠落)",
        "message": "Vertex AI に必要な Google ADC 資格情報が端末内に見つかりません。\n\n【原因】\nCould not automatically determine credentials.\n\n【対処方法】\ngcloud CLI による認証（gcloud auth application-default login）を行うか、\n環境変数 GOOGLE_APPLICATION_CREDENTIALS の設定をお願いします。",
        "trigger": "録音開始時: Vertex AI の Google ADC 資格情報が見つからない",
    },
    {
        "id": 12,
        "file": "main.py",
        "line": 1817,
        "category": "1. メイン画面 (録音事前検査)",
        "icon": "error",
        "type": "ok",
        "title": "録音開始エラー (APIキー未設定)",
        "message": "テスト環境(Google AI Studio)に必要な API キーが設定されていません。\n\n「AI接続設定」画面を開き、API キーを入力・保存してください。",
        "trigger": "録音開始時: AI Studio 用 APIキー未設定",
    },
    # 2. メイン画面 (録音・再生・マイク) - 5件
    # ----------------------------------------------------
    {
        "id": 13,
        "file": "main.py",
        "line": 1880,
        "category": "2. メイン画面 (録音・再生・マイク)",
        "icon": "error",
        "type": "ok",
        "title": "マイク接続エラー",
        "message": "設定されている録音マイクが見つかりません:\nDevice not found: USB Audio Device\n\nUSB接続を確認するか、「🎤 マイク設定」画面でマイクを選択してください。",
        "trigger": "録音開始時: 指定マイクがPCから切断・未検出",
    },
    {
        "id": 14,
        "file": "main.py",
        "line": 1889,
        "category": "2. メイン画面 (録音・再生・マイク)",
        "icon": "error",
        "type": "ok",
        "title": "録音開始エラー",
        "message": "録音マイクの初期化・開始に失敗しました:\n[PaErrorCode -9998] Invalid number of channels",
        "trigger": "録音開始時: PyAudio/PortAudio ストリーム初期化エラー",
    },
    {
        "id": 15,
        "file": "main.py",
        "line": 2100,
        "category": "2. メイン画面 (録音・再生・マイク)",
        "icon": "error",
        "type": "ok",
        "title": "録音中断（マイク切断検知）",
        "message": "録音中にマイクの切断または音声入力の停止を検知しました。\n\n【重要】切断直前までの音声データ（45.2秒）は安全に確定保存されました。\n「録音された音声データ」一覧から確認・再生可能です。\n\nマイクのUSB接続を確認の上、再度録音を行ってください。",
        "trigger": "録音中: マイクのUSB抜去・ハードウェア障害検知 (F-02)",
    },
    {
        "id": 16,
        "file": "main.py",
        "line": 2354,
        "category": "2. メイン画面 (録音・再生・マイク)",
        "icon": "error",
        "type": "ok",
        "title": "音声ファイル未検出",
        "message": "選択された音声ファイル '20261025_142010_TEST.wav' が見つかりません。\n外部エクスプローラー等で移動・リネーム・または削除された可能性があります。\n\n録音一覧を最新の状態に更新します。",
        "trigger": "録音再生時: 音声ファイルがディスク上に不在",
    },
    {
        "id": 17,
        "file": "main.py",
        "line": 2450,
        "category": "2. メイン画面 (録音・再生・マイク)",
        "icon": "error",
        "type": "ok",
        "title": "削除失敗 (ファイルアクセス拒否)",
        "message": "音声ファイルを削除できませんでした:\n\nファイル: 20261025_143000_TEST.wav\n\nファイルが別プロセス（メディアプレイヤーやセキュリティスキャン等）で使用されている可能性があります。\n\n※元音声ファイルは保護されており、リストに残存します。",
        "trigger": "録音一覧削除時: 他プロセスによるファイルロック検知",
    },

    # ----------------------------------------------------
    # 3. メイン画面 (送信・出自検証) - 4件
    # ----------------------------------------------------
    {
        "id": 18,
        "file": "main.py",
        "line": 2508,
        "category": "3. メイン画面 (送信・出自検証)",
        "icon": "warning",
        "type": "yes_no",
        "title": "未コピーカルテの警告",
        "message": "生成されたカルテ下書きがクリップボードにコピーされていません。\n\nこのまま新しい音声を送信すると、現在のカルテ内容は破棄されます。\n\n送信を続行しますか？",
        "trigger": "音声送信前チェック: 現在表示中のカルテが未コピー",
    },
    {
        "id": 19,
        "file": "main.py",
        "line": 2542,
        "category": "3. メイン画面 (送信・出自検証)",
        "icon": "error",
        "type": "ok",
        "title": "送信不可 (環境不一致)",
        "message": "この音声は【本番環境】で録音された実患者データとして識別されています。\n\n医療情報安全管理および誤送信防止のため、テスト環境への送信は固く禁止されています。\n\n本番環境プロファイルに切り替えてから送信するか、不要な場合はリストから削除してください。\n\n※元音声ファイルは保護されています。",
        "trigger": "音声送信時: 本番録音をTESTプロファイルで送信しようとした時",
    },
    {
        "id": 20,
        "file": "main.py",
        "line": 2554,
        "category": "3. メイン画面 (送信・出自検証)",
        "icon": "error",
        "type": "ok",
        "title": "音声ファイル未検出",
        "message": "選択された音声ファイル '20261025_144500_TEST.wav' が見つかりません。\n外部エクスプローラー等で移動・リネーム・または削除された可能性があります。\n\n録音一覧を最新の状態に更新します。",
        "trigger": "送信対象選択時: 音声ファイル不在",
    },
    {
        "id": 21,
        "file": "main.py",
        "line": 2613,
        "category": "3. メイン画面 (送信・出自検証)",
        "icon": "warning",
        "type": "yes_no",
        "title": "外部音声の送信確認",
        "header_text": "⚠️ 外部音声の送信確認 (テスト環境)",
        "yes_text": "送信する",
        "no_text": "キャンセル",
        "message": "この音声は MeSA で録音された音声ではありません。\n\nテスト環境（検証用）への送信となりますので、\n実際の診療音声（患者個人情報）ではないことをご確認の上、送信してください。\n\n送信を続行しますか？",
        "trigger": "外部ファイル送信時: テスト環境への外部音源送信確認",
    },

    # ----------------------------------------------------
    # 4. メイン画面 (設定オープンガード) - 5件 (重複統合済)
    # ----------------------------------------------------
    {
        "id": 22,
        "file": "main.py",
        "line": 2656,
        "category": "4. メイン画面 (設定オープンガード)",
        "icon": "warning",
        "type": "ok",
        "title": "録音中の操作制限",
        "message": "現在録音（診察）中です。設定を変更するには録音を停止してください。",
        "trigger": "録音中: 各種設定ボタン押下ガード (全設定共通)",
    },
    {
        "id": 23,
        "file": "main.py",
        "line": 2666,
        "category": "4. メイン画面 (設定オープンガード)",
        "icon": "error",
        "type": "ok",
        "title": "マイク設定画面起動エラー",
        "message": "マイク設定画面の起動に失敗しました:\n[WinError 2] 指定されたファイルが見つかりません。\n\n再度ボタンを押して起動するか、アプリの再起動をお試しください。\n上記にて改善しない場合は、アプリの再インストールをする必要があります。\n（※録音済みの音声データは保持されます）",
        "trigger": "マイク設定ダイアログ起動例外発生時",
    },
    {
        "id": 24,
        "file": "main.py",
        "line": 2692,
        "category": "4. メイン画面 (設定オープンガード)",
        "icon": "error",
        "type": "ok",
        "title": "プロンプト設定画面起動エラー",
        "message": "プロンプト設定画面の起動に失敗しました:\n[WinError 2] 指定されたファイルが見つかりません。\n\n再度ボタンを押して起動するか、アプリの再起動をお試しください。\n上記にて改善しない場合は、アプリの再インストールをする必要があります。\n（※録音済みの音声データは保持されます）",
        "trigger": "プロンプト設定ダイアログ起動例外発生時",
    },
    {
        "id": 25,
        "file": "main.py",
        "line": 2710,
        "category": "4. メイン画面 (設定オープンガード)",
        "icon": "error",
        "type": "ok",
        "title": "補助辞書設定画面起動エラー",
        "message": "補助辞書設定画面の起動に失敗しました:\n[WinError 2] 指定されたファイルが見つかりません。\n\n再度ボタンを押して起動するか、アプリの再起動をお試しください。\n上記にて改善しない場合は、アプリの再インストールをする必要があります。\n（※録音済みの音声データは保持されます）",
        "trigger": "辞書設定ダイアログ起動例外発生時",
    },
    {
        "id": 26,
        "file": "main.py",
        "line": 2780,
        "category": "4. メイン画面 (設定オープンガード)",
        "icon": "error",
        "type": "ok",
        "title": "AI接続設定画面起動エラー",
        "message": "AI接続設定画面の起動に失敗しました:\n[WinError 2] 指定されたファイルが見つかりません。\n\n再度ボタンを押して起動するか、アプリの再起動をお試しください。\n上記にて改善しない場合は、アプリの再インストールをする必要があります。\n（※録音済みの音声データは保持されます）",
        "trigger": "AI接続設定ダイアログ起動例外発生時",
    },
    # 5. メイン画面 (送信パイプライン事前検証) - 13件 (重複統合済)
    # ----------------------------------------------------
    {
        "id": 27,
        "file": "main.py",
        "line": 2838,
        "category": "5. メイン画面 (送信パイプライン事前検証)",
        "icon": "error",
        "type": "ok",
        "title": "送信対象ファイル未検出",
        "message": "送信対象の音声ファイルが見つかりません。\n\nファイル: 20261025_145000_TEST.wav",
        "trigger": "送信パイプライン: 送信対象WAVが見つからない",
    },
    {
        "id": 28,
        "file": "main.py",
        "line": 2856,
        "category": "5. メイン画面 (送信パイプライン事前検証)",
        "icon": "error",
        "type": "ok",
        "title": "接続プロファイル設定エラー",
        "message": "接続プロファイルの設定にエラーがあります。\n\n設定ファイルが不正に書き換えられたか、破損している可能性があります。\n「AI接続設定」画面を開き、設定内容をご確認・修正してください。\n\n※元音声ファイルは保護されています。",
        "trigger": "送信パイプライン: profiles.dat の読込・復号障害",
    },
    {
        "id": 29,
        "file": "main.py",
        "line": 2868,
        "category": "5. メイン画面 (送信パイプライン事前検証)",
        "icon": "error",
        "type": "ok",
        "title": "接続先エラー",
        "message": "アクティブな接続プロファイルが設定されていません。\n「AI接続設定」画面からプロファイルを選択・保存してください。\n※元音声ファイルは保護されています。",
        "trigger": "送信パイプライン: アクティブプロファイル未設定",
    },
    {
        "id": 30,
        "file": "main.py",
        "line": 2933,
        "category": "5. メイン画面 (送信パイプライン事前検証)",
        "icon": "error",
        "type": "ok",
        "title": "送信不可 (鍵管理ステータス異常)",
        "message": "音声出自検証鍵が利用できないため、送信を中止しました。\n\nステータス: NO_KEY\n\n鍵が未初期化、消失、または資格情報マネージャーにアクセス障害が発生しています。\n安全のためテスト環境・本番環境ともにすべての音声送信がブロックされています。\n\n※元音声ファイルは保護されています。",
        "trigger": "送信パイプライン: DPAPI署名鍵の欠落・異常検知",
    },
    {
        "id": 31,
        "file": "main.py",
        "line": 2954,
        "category": "5. メイン画面 (送信パイプライン事前検証)",
        "icon": "error",
        "type": "ok",
        "title": "送信エラー (ファイルアクセス拒否)",
        "message": "音声ファイルを開くことができませんでした:\n\n[WinError 32] プロセスはファイルにアクセスできません。別のプロセスが使用中です。\n\nファイルが別プロセス（メディアプレイヤーやセキュリティスキャン等）で使用されている可能性があります。\n\n※元音声ファイルは保護されています。",
        "trigger": "送信パイプライン: 送信直前のファイルロック・アクセス権限拒否検知",
    },
    {
        "id": 32,
        "file": "main.py",
        "line": 2970,
        "category": "5. メイン画面 (送信パイプライン事前検証)",
        "icon": "error",
        "type": "ok",
        "title": "送信不可 (出自検証例外)",
        "message": "音声データの検証中にエラーが発生しました:\nHeaderRIFFChunkCorrupted: invalid chunk size\n\n※元音声ファイルは保護されています。",
        "trigger": "送信パイプライン: WAVヘッダー読み込み例外検知",
    },
    {
        "id": 33,
        "file": "main.py",
        "line": 2983,
        "category": "5. メイン画面 (送信パイプライン事前検証)",
        "icon": "error",
        "type": "ok",
        "title": "送信不可 (出自検証エラー)",
        "message": "本番環境への送信が拒否されました。\n\nステータス: ProvenanceStatus.UNPROVENANCED\n詳細: 本番環境で録音された正規の署名音声ではありません。\n\n本番環境では未署名音声や他環境の音声、改ざんされた音声の送信は固く禁止されています。\n\n※元音声ファイルは保護されています。",
        "trigger": "送信パイプライン: 本番送信時に対象音声が本番署名と一致しない",
    },
    {
        "id": 34,
        "file": "main.py",
        "line": 3000,
        "category": "5. メイン画面 (送信パイプライン事前検証)",
        "icon": "error",
        "type": "ok",
        "title": "送信不可 (環境不一致)",
        "message": "この音声は【本番環境】で録音された実患者データとして識別されています。\n\n医療情報安全管理および誤送信防止のため、テスト環境への送信は固く禁止されています。\n\n本番環境プロファイルに切り替えてから送信するか、不要な場合はリストから削除してください。\n\n※元音声ファイルは保護されています。",
        "trigger": "送信パイプライン: TEST送信時に対象音声がPROD署名音声である",
    },
    {
        "id": 35,
        "file": "main.py",
        "line": 3027,
        "category": "5. メイン画面 (送信パイプライン事前検証)",
        "icon": "error",
        "type": "ok",
        "title": "送信不可 (音声破損または改ざん検知)",
        "message": "音声ファイルの検証に失敗しました。\n\nステータス: ProvenanceStatus.HASH_MISMATCH\n詳細: HMAC signature does not match audio payload.\n\n音声データが破損しているか、改変された可能性があるため送信できません。\n\n※元音声ファイルは保護されています。",
        "trigger": "送信パイプライン: HMAC署名不整合・音声バイト改ざん検知",
    },
    {
        "id": 36,
        "file": "main.py",
        "line": 3040,
        "category": "5. メイン画面 (送信パイプライン事前検証)",
        "icon": "error",
        "type": "ok",
        "title": "本番接続エラー",
        "message": "本番環境は Vertex AI と ADC 認証の組み合わせのみ許可されています。\n「AI接続設定」からプロファイル設定を修正してください。\n※元音声ファイルは保護されています。",
        "trigger": "送信パイプライン: 本番プロファイルが Vertex AI / ADC 以外",
    },
    {
        "id": 37,
        "file": "main.py",
        "line": 3051,
        "category": "5. メイン画面 (送信パイプライン事前検証)",
        "icon": "error",
        "type": "ok",
        "title": "本番リージョン不正",
        "message": "本番環境のリージョンは国内（東京/大阪）のみ許可されています。\n指定値: us-central1\n「AI接続設定」から国内リージョンを選択してください。\n※元音声ファイルは保護されています。",
        "trigger": "送信パイプライン: 本番リージョンが国内以外",
    },
    {
        "id": 38,
        "file": "main.py",
        "line": 3081,
        "category": "5. メイン画面 (送信パイプライン事前検証)",
        "icon": "error",
        "type": "ok",
        "title": "プロジェクトID設定エラー",
        "message": "Vertex AIを利用するプロファイルではGoogle CloudプロジェクトIDの設定が必須です。\n「AI接続設定」からプロジェクトIDを設定してください。\n※元音声ファイルは保護されています。",
        "trigger": "送信パイプライン: Vertex AI でプロジェクトID空",
    },
    {
        "id": 39,
        "file": "main.py",
        "line": 3075,
        "category": "5. メイン画面 (送信パイプライン事前検証)",
        "icon": "error",
        "type": "ok",
        "title": "テスト認証エラー",
        "message": "Google AI Studio 用の API キーが登録されていません。\n「AI接続設定」画面を開き、APIキーを設定・保存してください。\n※元音声ファイルは保護されています。",
        "trigger": "送信パイプライン: AI Studio 用 APIキー未登録",
    },

    # ----------------------------------------------------
    # 6. メイン画面 (送信結果・終了クリーンアップ・多重起動) - 5件
    # ----------------------------------------------------
    {
        "id": 40,
        "file": "main.py",
        "line": 3240,
        "category": "6. メイン画面 (送信結果・終了クリーンアップ・多重起動)",
        "icon": "error",
        "type": "ok",
        "title": "AI通信・生成エラー",
        "message": "音声の送信・カルテ生成に失敗しました。\n\n詳細: [503 Service Unavailable] The model is currently overloaded. Please try again later.\n\n※元の録音データは安全に保持されています。",
        "trigger": "AI生成パイプライン: Gemini API 呼び出し失敗・例外発生",
    },
    {
        "id": 41,
        "file": "main.py",
        "line": 3319,
        "category": "6. メイン画面 (送信結果・終了クリーンアップ・多重起動)",
        "icon": "warning",
        "type": "ok",
        "title": "音声ファイル自動削除の失敗",
        "message": "SOAPカルテ下書きは正常に受信されましたが、送信元音声ファイルの自動削除に失敗しました。\n\nファイルが別プロセス等によってロックされている可能性があります。\n音声ファイルはディスク上に残存していますので、手動で削除するか、終了時削除プロトコルをご利用ください。",
        "trigger": "SOAP受信後: 送信済み音声の自動削除失敗 (F-04)",
    },
    {
        "id": 42,
        "file": "main.py",
        "line": 3380,
        "category": "6. メイン画面 (送信結果・終了クリーンアップ・多重起動)",
        "icon": "warning",
        "type": "yes_no",
        "title": "未コピーカルテの警告",
        "message": "生成されたカルテ下書きがクリップボードにコピーされていません。\n終了してもよろしいですか？",
        "trigger": "アプリ終了時: 生成カルテ未コピーの警告 (F-05)",
    },
    {
        "id": 43,
        "file": "main.py",
        "line": 3617,
        "category": "6. メイン画面 (送信結果・終了クリーンアップ・多重起動)",
        "icon": "warning",
        "type": "yes_no",
        "title": "本番録音削除失敗（個人情報残存リスク）",
        "yes_text": "戻る（他ソフトを閉じて再試行）",
        "no_text": "リスクを承諾して終了",
        "btn_primary_color": "#1565c0",
        "btn_primary_hover": "#0d47a1",
        "message": "本番音声ファイル（1件）の削除に失敗しました。\nファイルが別プロセス（メディアプレイヤーやセキュリティスキャン等）で使用されている可能性があります。\n\n【重大な個人情報の残存リスク】\n端末内に患者音声が残存しています。必ず音声ファイルを使用しているプロセスを確認・終了した上で、手動で削除するか、終了時削除プロトコルで確実に削除してください。\n\n［残存ファイル］\n・20261025_150000_PROD.wav\n\nこのまま終了しますか？（「戻る」を選ぶと他ソフトを閉じて削除を再試行できます）",
        "trigger": "終了時クリーンアップ: 本番録音の強制削除失敗時 (F-03)",
    },
    {
        "id": 44,
        "file": "main.py",
        "line": 3670,
        "category": "6. メイン画面 (送信結果・終了クリーンアップ・多重起動)",
        "icon": "warning",
        "type": "ok",
        "title": "多重起動エラー",
        "message": "MeSA は既に起動しています。",
        "trigger": "アプリ起動時: Mutex による多重起動検知",
    },

    # ----------------------------------------------------
    # 7. AI接続設定 - 13件
    # ----------------------------------------------------
    {
        "id": 45,
        "file": "profile_dialog_ctk.py",
        "line": 209,
        "category": "7. AI接続設定",
        "icon": "question",
        "type": "yes_no",
        "title": "設定初期化の確認",
        "message": "既存の接続プロファイル設定がすべて初期化されます。\nよろしいですか？",
        "trigger": "プロファイル設定: 初期化ボタン押下時",
    },
    {
        "id": 46,
        "file": "profile_dialog_ctk.py",
        "line": 167,
        "category": "7. AI接続設定",
        "icon": "question",
        "type": "yes_no",
        "title": "設定ファイル異常",
        "message": "接続設定ファイル (profiles.dat) に異常または破損が検知されたため読み込めません。\n\n詳細: [Errno 2] No such file or directory または 不正な海外リージョンが設定されています\n\n【はい】接続設定を初期化して開く\n【いいえ】開かずに戻る",
        "trigger": "プロファイル設定: profiles.dat 構文破損・復号失敗・リージョン違反検知時",
    },
    {
        "id": 47,
        "file": "profile_dialog_ctk.py",
        "line": 1392,
        "category": "7. AI接続設定",
        "icon": "warning",
        "type": "ok",
        "title": "プロファイル未選択",
        "message": "複製するプロファイルを選択してください。",
        "trigger": "プロファイル設定: 未選択で複製ボタン押下時",
    },
    {
        "id": 48,
        "file": "profile_dialog_ctk.py",
        "line": 1427,
        "category": "7. AI接続設定",
        "icon": "warning",
        "type": "ok",
        "title": "削除対象未選択",
        "message": "削除するプロファイルを選択してください。",
        "trigger": "プロファイル設定: 未選択で削除ボタン押下時",
    },
    {
        "id": 49,
        "file": "profile_dialog_ctk.py",
        "line": 1432,
        "category": "7. AI接続設定",
        "icon": "question",
        "type": "yes_no",
        "title": "削除確認",
        "message": "プロファイル「開発用テスト環境」を削除しますか？\n（設定保存時に資格情報も破棄されます）",
        "trigger": "プロファイル設定: プロファイル削除確認",
    },
    {
        "id": 50,
        "file": "profile_dialog_ctk.py",
        "line": 1455,
        "category": "7. AI接続設定",
        "icon": "warning",
        "type": "ok",
        "title": "接続先未選択",
        "message": "使用する接続先プロファイルを選択してください。",
        "trigger": "AI接続設定: 未選択で「★ この接続先を使用する」ボタン押下時",
    },
    {
        "id": 51,
        "file": "profile_dialog_ctk.py",
        "line": 1469,
        "category": "7. AI接続設定",
        "icon": "warning",
        "type": "ok",
        "title": "テスト対象未選択",
        "message": "テストするプロファイルを選択してください。",
        "trigger": "プロファイル設定: 未選択で接続テストボタン押下時",
    },
    {
        "id": 52,
        "file": "profile_dialog_ctk.py",
        "line": 1488,
        "category": "7. AI接続設定",
        "icon": "error",
        "type": "ok",
        "title": "接続テストエラー",
        "message": "APIキーが設定されていません。APIキーを入力してからテストしてください。",
        "trigger": "プロファイル設定: AI Studio 接続テスト前チェック",
    },
    {
        "id": 53,
        "file": "profile_dialog_ctk.py",
        "line": 1498,
        "category": "7. AI接続設定",
        "icon": "error",
        "type": "ok",
        "title": "接続テストエラー",
        "message": "Vertex AI では GCPプロジェクトID の入力が必須です。",
        "trigger": "プロファイル設定: Vertex AI 接続テスト前チェック",
    },
    {
        "id": 54,
        "file": "profile_dialog_ctk.py",
        "line": 1746,
        "category": "7. AI接続設定",
        "icon": "info",
        "type": "ok",
        "title": "保存完了",
        "message": "接続プロファイルの設定を保存しました。そのままテストや編集を継続できます。",
        "trigger": "プロファイル設定: 保存ボタン押下完了時",
    },
    {
        "id": 55,
        "file": "profile_dialog_ctk.py",
        "line": 1751,
        "category": "7. AI接続設定",
        "icon": "error",
        "type": "ok",
        "title": "保存エラー",
        "message": "設定の保存中にエラーが発生しました:\n[Errno 13] Permission denied: 'profiles.dat'",
        "trigger": "AI接続設定: 設定ファイル(profiles.dat)保存時のIO例外",
    },
    {
        "id": 56,
        "file": "profile_dialog_ctk.py",
        "line": 1760,
        "category": "7. AI接続設定",
        "icon": "error",
        "type": "ok",
        "title": "保存エラー",
        "message": "設定の保存中にエラーが発生しました:\nKeyringLocked: Unable to store credential into Windows Credential Manager.",
        "trigger": "プロファイル設定: Windows資格情報マネージャーへのAPIキー暗号化保存失敗",
    },
    {
        "id": 57,
        "file": "profile_dialog_ctk.py",
        "line": 1772,
        "category": "7. AI接続設定",
        "icon": "question",
        "type": "yes_no",
        "title": "変更の破棄確認",
        "message": "編集中のプロファイル設定やAPIキーの変更が保存されていません。\n変更を破棄して画面を閉じますか？",
        "trigger": "プロファイル設定: 未保存状態で画面を閉じる時",
    },

    # ----------------------------------------------------
    # 8. 補助辞書設定 - 8件
    # ----------------------------------------------------
    {
        "id": 58,
        "file": "dict_dialog_ctk.py",
        "line": 76,
        "category": "8. 補助辞書設定",
        "icon": "error",
        "type": "ok",
        "title": "読込エラー",
        "message": "辞書設定ファイル (dictionary.json) の読み込みに失敗しました:\nExpecting value: line 1 column 1 (char 0)\n\n※既存のファイル内容は保護されています。",
        "trigger": "補助辞書設定: dictionary.json 読み込み失敗時",
    },
    {
        "id": 59,
        "file": "dict_dialog_ctk.py",
        "line": 672,
        "category": "8. 補助辞書設定",
        "icon": "warning",
        "type": "ok",
        "title": "入力エラー",
        "message": "語句（正式名称）を入力してください。",
        "trigger": "補助辞書設定: 新規登録時に語句が未入力",
    },
    {
        "id": 60,
        "file": "dict_dialog_ctk.py",
        "line": 701,
        "category": "8. 補助辞書設定",
        "icon": "question",
        "type": "yes_no",
        "title": "重複確認",
        "message": "用語「ロキソプロフェン」は既に登録されています。\n既存の登録内容を上書き更新しますか？",
        "trigger": "補助辞書設定: 登録済み用語と重複する語句の追加時",
    },
    {
        "id": 61,
        "file": "dict_dialog_ctk.py",
        "line": 720,
        "category": "8. 補助辞書設定",
        "icon": "warning",
        "type": "ok",
        "title": "選択エラー",
        "message": "削除する用語を一覧から選択してください。",
        "trigger": "補助辞書設定: 未選択で削除ボタン押下時",
    },
    {
        "id": 62,
        "file": "dict_dialog_ctk.py",
        "line": 725,
        "category": "8. 補助辞書設定",
        "icon": "question",
        "type": "yes_no",
        "title": "削除確認",
        "message": "用語「レルヴェア」を辞書から削除しますか？",
        "trigger": "補助辞書設定: 用語削除確認",
    },
    {
        "id": 63,
        "file": "dict_dialog_ctk.py",
        "line": 785,
        "category": "8. 補助辞書設定",
        "icon": "error",
        "type": "ok",
        "title": "保存エラー",
        "message": "辞書設定の保存中にエラーが発生しました:\n[Errno 13] Permission denied: 'dictionary.json'",
        "trigger": "補助辞書設定: dictionary.json 保存例外",
    },
    {
        "id": 64,
        "file": "dict_dialog_ctk.py",
        "line": 790,
        "category": "8. 補助辞書設定",
        "icon": "info",
        "type": "ok",
        "title": "保存完了",
        "message": "補助辞書の設定を保存しました。そのまま編集を継続できます。",
        "trigger": "補助辞書設定: 保存ボタン押下完了時",
    },
    {
        "id": 65,
        "file": "dict_dialog_ctk.py",
        "line": 801,
        "category": "8. 補助辞書設定",
        "icon": "question",
        "type": "yes_no",
        "title": "変更の破棄確認",
        "message": "編集中の用語辞書の内容が保存されていません。\n変更を破棄して画面を閉じますか？",
        "trigger": "補助辞書設定: 未保存状態で画面を閉じる時",
    },

    # ----------------------------------------------------
    # 9. マイク設定 - 8件
    # ----------------------------------------------------
    {
        "id": 66,
        "file": "mic_dialog_ctk.py",
        "line": 795,
        "category": "9. マイク設定",
        "icon": "error",
        "type": "ok",
        "title": "接続エラー",
        "message": "選択されたマイク 'USB Audio Device' は現在Windowsに認識されていません。\nUSB接続を確認するか、別のマイクを選択してください。",
        "trigger": "マイク設定: テスト録音開始時にマイク未認識",
    },
    {
        "id": 67,
        "file": "mic_dialog_ctk.py",
        "line": 806,
        "category": "9. マイク設定",
        "icon": "error",
        "type": "ok",
        "title": "テスト録音エラー",
        "message": "マイクの初期化・開始に失敗しました:\n[PaErrorCode -9996] Invalid device ID",
        "trigger": "マイク設定: テスト録音ストリーム初期化失敗",
    },
    {
        "id": 68,
        "file": "mic_dialog_ctk.py",
        "line": 893,
        "category": "9. マイク設定",
        "icon": "warning",
        "type": "ok",
        "title": "再生エラー",
        "message": "テスト音声ファイルが見つかりません。\n再度テスト録音を行ってください。",
        "trigger": "マイク設定: テスト録音未実施で再生ボタン押下",
    },
    {
        "id": 69,
        "file": "mic_dialog_ctk.py",
        "line": 916,
        "category": "9. マイク設定",
        "icon": "error",
        "type": "ok",
        "title": "再生エラー",
        "message": "テスト音声の再生に失敗しました:\n[PaErrorCode -9997] Invalid sample rate",
        "trigger": "マイク設定: テスト音声再生エラー",
    },
    {
        "id": 70,
        "file": "mic_dialog_ctk.py",
        "line": 1073,
        "category": "9. マイク設定",
        "icon": "error",
        "type": "ok",
        "title": "設定エラー",
        "message": "未接続のマイク 'Disconnected Device' は通常録音用として設定できません。\n接続されているマイクを選択してください。",
        "trigger": "マイク設定: 切断中マイクを設定保存しようとした時",
    },
    {
        "id": 71,
        "file": "mic_dialog_ctk.py",
        "line": 1084,
        "category": "9. マイク設定",
        "icon": "warning",
        "type": "yes_no",
        "title": "失敗マイクの選択",
        "message": "選択されているマイク 'Built-in Microphone' は、動作確認テストで「要確認・失敗」と記録されています。\n\n本当にこのマイクを設定しますか？",
        "trigger": "マイク設定: 動作テスト未達・失敗マイクの設定確認",
    },
    {
        "id": 72,
        "file": "mic_dialog_ctk.py",
        "line": 1135,
        "category": "9. マイク設定",
        "icon": "info",
        "type": "ok",
        "title": "保存完了",
        "message": "マイク設定を保存しました。そのままテストを継続できます。",
        "trigger": "マイク設定: 保存ボタン押下完了時",
    },
    {
        "id": 73,
        "file": "mic_dialog_ctk.py",
        "line": 1148,
        "category": "9. マイク設定",
        "icon": "question",
        "type": "yes_no",
        "title": "変更の破棄確認",
        "message": "録音マイクの変更が保存されていません。\n変更を破棄して画面を閉じますか？\n（破棄した場合、元のマイク設定に戻ります）",
        "trigger": "マイク設定: マイク変更後に未保存で画面を閉じる時",
    },

    # ----------------------------------------------------
    # 10. 記録書式・プロンプト設定 - 4件
    # ----------------------------------------------------
    {
        "id": 74,
        "file": "prompt_dialog_ctk.py",
        "line": 213,
        "category": "10. 記録書式・プロンプト設定",
        "icon": "error",
        "type": "ok",
        "title": "保存エラー",
        "message": "設定の保存中にエラーが発生しました:\n[Errno 13] Permission denied: 'soap_instructions.txt'",
        "trigger": "プロンプト設定: ファイル書き込み失敗時",
    },
    {
        "id": 75,
        "file": "prompt_dialog_ctk.py",
        "line": 218,
        "category": "10. 記録書式・プロンプト設定",
        "icon": "info",
        "type": "ok",
        "title": "保存完了",
        "message": "プロンプト設定を保存しました。そのまま編集を継続できます。",
        "trigger": "プロンプト設定: 保存ボタン押下完了時",
    },
    {
        "id": 76,
        "file": "prompt_dialog_ctk.py",
        "line": 226,
        "category": "10. 記録書式・プロンプト設定",
        "icon": "question",
        "type": "yes_no",
        "title": "初期設定への復元確認",
        "message": "SOAP生成指示を標準の初期テンプレートに戻しますか？\n（現在の編集内容は上書きされます）",
        "trigger": "プロンプト設定: 初期化ボタン押下時",
    },
    {
        "id": 77,
        "file": "prompt_dialog_ctk.py",
        "line": 240,
        "category": "10. 記録書式・プロンプト設定",
        "icon": "question",
        "type": "yes_no",
        "title": "変更の破棄確認",
        "message": "編集中の内容が保存されていません。\n変更を破棄して画面を閉じますか？",
        "trigger": "プロンプト設定: 未保存状態で画面を閉じる時",
    },

    # ----------------------------------------------------
    # 11. 個別独自モーダル (CTkToplevel) - 9件
    # ----------------------------------------------------
    {
        "id": 78,
        "file": "main.py",
        "line": 370,
        "category": "11. 個別独自モーダル (CTkToplevel)",
        "is_custom_modal": False,
        "icon": "warning",
        "type": "ok",
        "title": "本番環境の残存音声検知",
        "header_text": "本番環境の録音音声が 2 件残っています",
        "ok_text": "確認（一覧へ戻る）",
        "message": "本番環境での未処理の録音音声が 2 件残っています。\n前回の終了時に処理されなかった可能性があります。\n\n個人情報保護のため、既存音声の一覧から確認し、必要な処理を行ってください。\n※ 音声は自動削除されません。",
        "trigger": "アプリ起動時: 前回残存本番録音の検知 (F-06)",
    },
    {
        "id": 79,
        "file": "main.py",
        "line": 1846,
        "category": "11. 個別独自モーダル (CTkToplevel)",
        "is_custom_modal": True,
        "modal_type": "connection_unverified",
        "title": "AI接続テスト未実施の警告",
        "message": "選択されている接続先「Google AI Studio（テスト環境）」は、接続テストによる疎通確認が行われていません。\n（現在の状態: 未検証）\n\n接続設定に誤りがある場合、録音後にSOAP生成が失敗する可能性があります。\nこのまま録音を開始しますか？",
        "trigger": "録音開始時: アクティブプロファイルが未検証 (J-06)",
    },
    {
        "id": 80,
        "file": "main.py",
        "line": 1653,
        "category": "11. 個別独自モーダル (CTkToplevel)",
        "is_custom_modal": True,
        "modal_type": "unsaved_warning",
        "title": "未コピーカルテの警告",
        "message": "生成されたカルテ下書きがクリップボードにコピーされていません。\n\n新しい録音を開始すると、現在のカルテ内容は破棄されます。\n\n録音を開始しますか？",
        "trigger": "録音開始時: 直前カルテ未コピー",
    },
    {
        "id": 81,
        "file": "main.py",
        "line": 3402,
        "category": "11. 個別独自モーダル (CTkToplevel)",
        "is_custom_modal": True,
        "modal_type": "recording_exit",
        "title": "録音中の終了確認",
        "message": "現在録音中です。アプリを終了しますか？\n\n※終了すると、現在録音中の音声は破棄されます。\n（誤って「×」を押した場合は「戻る」を押してください）",
        "trigger": "録音中にウィンドウの「×」ボタン押下時",
    },
    {
        "id": 82,
        "file": "main.py",
        "line": 3507,
        "category": "11. 個別独自モーダル (CTkToplevel)",
        "is_custom_modal": True,
        "modal_type": "prod_exit_cleanup",
        "title": "本番環境の録音クリーンアップ確認",
        "message": "本番環境で録音された内部音声ファイルが 2 件残っています。\n個人情報保護のため、不要な音声は削除して終了することを推奨します。\n\n【残存ファイル】\n- 20261025_151000_PROD.wav\n- 20261025_151230_PROD.wav",
        "trigger": "アプリ終了時: 未削除本番録音の確認 (F-03)",
    },
    {
        "id": 83,
        "file": "profile_dialog_ctk.py",
        "line": 1523,
        "category": "11. 個別独自モーダル (CTkToplevel)",
        "is_custom_modal": False,
        "icon": "info",
        "type": "ok",
        "ok_text": "閉じる",
        "title": "AI接続テスト結果 (疎通成功)",
        "message": "テスト環境にて接続テスト成功（HTTP 200 OK）\n・プロバイダー：Google AI Studio　モデル：gemini-2.5-flash\n・応答時間：412ms",
        "trigger": "接続プロファイル画面: 接続テスト疎通成功時 (J-06)",
    },
    {
        "id": 84,
        "file": "profile_dialog_ctk.py",
        "line": 1535,
        "category": "11. 個別独自モーダル (CTkToplevel)",
        "is_custom_modal": False,
        "icon": "error",
        "type": "ok",
        "ok_text": "閉じる",
        "title": "AI接続テスト結果 (接続エラー)",
        "message": "接続テストに失敗しました。設定を見直してください。\n原因：APIキー認証エラー (403 Forbidden)\n詳細：API_KEY_INVALID: The provided API key is invalid or expired.",
        "trigger": "接続プロファイル画面: 接続テスト疎通失敗時 (認証/モデル不備等)",
    },
    {
        "id": 85,
        "file": "profile_dialog_ctk.py",
        "line": 1426,
        "category": "11. 個別独自モーダル (CTkToplevel)",
        "is_custom_modal": False,
        "icon": "error",
        "type": "ok",
        "ok_text": "閉じる",
        "title": "AI接続テスト結果 (20秒タイムアウト)",
        "message": "接続テストがタイムアウト（20秒）しました。\nMeSAの接続設定のほか、Wi-Fi接続環境やPC設定を含めて確認してください。",
        "trigger": "接続プロファイル画面: 接続テストが20秒以上応答なし時",
    },    {
        "id": 86,
        "file": "profile_dialog_ctk.py",
        "line": 169,
        "category": "11. 個別独自モーダル (CTkToplevel)",
        "is_custom_modal": True,
        "icon": "warning",
        "type": "ok",
        "ok_text": "閉じる",
        "title": "Google Cloud CLI 未検出",
        "message": "Google Cloud CLI (gcloud.cmd) が検出されませんでした。\n未インストール、またはPATHが設定されていない可能性があります。\nインストール後にMeSAを再起動してください。",
        "trigger": "ADC認証/解除: gcloud.cmd 未検出時",
    },
    {
        "id": 87,
        "file": "profile_dialog_ctk.py",
        "line": 1813,
        "category": "7. AI接続設定",
        "is_custom_modal": False,
        "icon": "question",
        "type": "yesno",
        "yes_text": "認証開始",
        "no_text": "キャンセル",
        "title": "ADC認証の開始確認",
        "message": "Googleのブラウザ画面を開き、ADC認証を開始します。\n\n【確認事項】\n・ブラウザ画面で、利用者自身がGoogleアカウントを使って認証を行います。\n・既存のADC認証情報がある場合、今回の認証で上書きされます。\n・同じADC認証情報を使用しているほかのアプリにも影響する場合があります。\n・認証情報そのものは、MeSAが独自に管理・保存するものではありません。\n\n認証を開始しますか？",
        "trigger": "AI接続設定: 「ADC認証を開始」ボタン押下時",
    },
    {
        "id": 88,
        "file": "profile_dialog_ctk.py",
        "line": 1754,
        "category": "7. AI接続設定",
        "is_custom_modal": False,
        "icon": "info",
        "type": "ok",
        "ok_text": "OK",
        "title": "ADC認証コマンド完了",
        "message": "ADC認証コマンドが正常終了しました。\n\nVertex AIを利用できることを確認するには、続けて［接続テスト］を実行してください。",
        "trigger": "ADC認証: コマンド正常終了時 (exit code 0)",
    },
    {
        "id": 89,
        "file": "profile_dialog_ctk.py",
        "line": 1761,
        "category": "7. AI接続設定",
        "is_custom_modal": False,
        "icon": "warning",
        "type": "ok",
        "ok_text": "閉じる",
        "title": "ADC認証未完了",
        "message": "ADC認証が完了しなかったか、中断されました。（終了コード: 1）",
        "trigger": "ADC認証: コマンド異常終了・キャンセル時",
    },
    {
        "id": 90,
        "file": "profile_dialog_ctk.py",
        "line": 1860,
        "category": "7. AI接続設定",
        "is_custom_modal": False,
        "icon": "warning",
        "type": "yesno",
        "yes_text": "解除実行",
        "no_text": "キャンセル",
        "title": "ADC認証の解除確認",
        "message": "Google Cloud CLIで作成されたADC認証情報の解除を行います。\n\n【確認事項】\n・対象となるADC認証情報を解除し、ローカルの認証情報ファイルを削除する処理を実行します。\n・対象の認証情報が元から存在しない場合は、状態に変化がないことがあります。\n・同じ認証情報を使用しているほかのアプリにも影響する場合があります。\n・Google Cloud CLI自体のログイン状態を解除する操作ではありません。\n・環境変数などで別の認証情報が指定されている場合、その認証情報はこの操作では解除されません。\n\nADC認証情報の解除処理を実行しますか？",
        "trigger": "AI接続設定: 「ADC認証を解除」ボタン押下時",
    },
    {
        "id": 91,
        "file": "profile_dialog_ctk.py",
        "line": 1768,
        "category": "7. AI接続設定",
        "is_custom_modal": False,
        "icon": "info",
        "type": "ok",
        "ok_text": "OK",
        "title": "ADC認証解除コマンド完了",
        "message": "ADC認証解除コマンドが正常終了しました。\n\nGoogle Cloud CLIが管理するローカルADC認証情報の解除処理が完了しました。\n\n※ GOOGLE_APPLICATION_CREDENTIALS などで別途指定された認証情報は、この操作では解除されません。\n\n接続状態を未検証に戻しました。",
        "trigger": "ADC認証解除: コマンド正常終了時 (exit code 0)",
    },
    {
        "id": 92,
        "file": "profile_dialog_ctk.py",
        "line": 1777,
        "category": "7. AI接続設定",
        "is_custom_modal": False,
        "icon": "warning",
        "type": "ok",
        "ok_text": "閉じる",
        "title": "ADC認証解除失敗",
        "message": "ADC認証情報の解除に失敗したか、中断されました。（終了コード: 1）",
        "trigger": "ADC認証解除: コマンド異常終了・キャンセル時",
    },

]

# 文字数順ソート用の計算を追加
for item in DIALOG_CATALOG:
    item["char_count"] = len(item["message"])


class DialogPreviewGalleryApp(ctk.CTk):
    """全ダイアログ・モーダル確認ギャラリー GUI"""

    def __init__(self):
        super().__init__()
        self.title("MeSA 全ダイアログ・モーダル確認ギャラリー (文字サイズ・レイアウト検証ツール)")
        self.geometry("1120x820")
        self.minsize(980, 680)

        # 連続確認用ステート
        self.continuous_mode = False
        self.continuous_index = 0
        self.continuous_list = []
        self._current_dlg = None

        # Escキーでいつでも連続確認を安全に中断可能
        self.bind_all("<Escape>", lambda e: self._stop_continuous_mode())

        self._init_ui()

    def _init_ui(self):
        # 1. 最上部ヘッダー
        hdr_frame = ctk.CTkFrame(self, fg_color="#1e293b", corner_radius=0)
        hdr_frame.pack(fill="x", side="top", padx=0, pady=0)

        ctk.CTkLabel(
            hdr_frame,
            text="🔬 MeSA 全ダイアログ・モーダル確認ギャラリー",
            font=ctk.CTkFont(family=ctk_messagebox.DEFAULT_JP_FONT, size=18, weight="bold"),
            text_color="#ffffff",
        ).pack(anchor="w", padx=20, pady=(14, 4))

        # 現在のフォントサイズ設定情報
        font_info = (
            f"【現在の共通フォント設定】 フォント: {ctk_messagebox.DEFAULT_JP_FONT}  |  "
            f"見出し: {ctk_messagebox.HEADER_FONT_SIZE}pt (太字)  |  "
            f"本文: {ctk_messagebox.BODY_FONT_SIZE}pt (通常)  |  "
            f"ボタン: {ctk_messagebox.BUTTON_FONT_SIZE}pt (通常)\n"
            f"※文字サイズを変更したい場合は ctk_messagebox.py の定数を変更して本ツールを再起動してください。"
        )
        ctk.CTkLabel(
            hdr_frame,
            text=font_info,
            font=ctk.CTkFont(family=ctk_messagebox.DEFAULT_JP_FONT, size=11),
            text_color="#94a3b8",
            justify="left",
        ).pack(anchor="w", padx=20, pady=(0, 12))

        # 2. コントロールバー（連続確認 ＆ 検索・タブ）
        ctrl_frame = ctk.CTkFrame(self, fg_color="#f1f5f9", corner_radius=0)
        ctrl_frame.pack(fill="x", side="top", padx=0, pady=0)

        # 連続確認ボタン
        btn_box = ctk.CTkFrame(ctrl_frame, fg_color="transparent")
        btn_box.pack(side="left", padx=16, pady=10)

        self.btn_continuous = ctk.CTkButton(
            btn_box,
            text="▶ 連続確認スタート (1番から順次プレビュー)",
            font=ctk.CTkFont(family=ctk_messagebox.DEFAULT_JP_FONT, size=13, weight="bold"),
            fg_color="#0284c7",
            hover_color="#0369a1",
            text_color="#ffffff",
            width=280,
            height=34,
            command=self._start_continuous_mode,
        )
        self.btn_continuous.pack(side="left", padx=(0, 8))

        self.btn_stop_continuous = ctk.CTkButton(
            btn_box,
            text="⏹ 連続確認を停止",
            font=ctk.CTkFont(family=ctk_messagebox.DEFAULT_JP_FONT, size=12),
            fg_color="#e2e8f0",
            hover_color="#cbd5e1",
            text_color="#475569",
            width=120,
            height=34,
            state="disabled",
            command=self._stop_continuous_mode,
        )
        self.btn_stop_continuous.pack(side="left", padx=4)

        self.lbl_status = ctk.CTkLabel(
            btn_box,
            text=f"全 {len(DIALOG_CATALOG)} 件のダイアログが登録されています",
            font=ctk.CTkFont(family=ctk_messagebox.DEFAULT_JP_FONT, size=12),
            text_color="#334155",
        )
        self.lbl_status.pack(side="left", padx=12)

        # 3. 表示切替タブバー (デフォルト: カテゴリ別)
        tab_frame = ctk.CTkFrame(self, fg_color="#e2e8f0", corner_radius=0)
        tab_frame.pack(fill="x", side="top", padx=0, pady=0)

        self.current_mode = "category"  # "category"（デフォルト）または "worst"

        self.btn_tab_cat = ctk.CTkButton(
            tab_frame,
            text="📁 カテゴリ・ファイル別",
            font=ctk.CTkFont(family=ctk_messagebox.DEFAULT_JP_FONT, size=13, weight="bold"),
            fg_color="#ffffff",
            text_color="#0f172a",
            hover_color="#ffffff",
            corner_radius=0,
            height=36,
            command=lambda: self._switch_tab("category"),
        )
        self.btn_tab_cat.pack(side="left", padx=(16, 2), pady=(4, 0))

        self.btn_tab_worst = ctk.CTkButton(
            tab_frame,
            text="🚨 文字数の多い順 (ワースト順・長文チェック)",
            font=ctk.CTkFont(family=ctk_messagebox.DEFAULT_JP_FONT, size=13, weight="normal"),
            fg_color="#cbd5e1",
            text_color="#475569",
            hover_color="#e2e8f0",
            corner_radius=0,
            height=36,
            command=lambda: self._switch_tab("worst"),
        )
        self.btn_tab_worst.pack(side="left", padx=2, pady=(4, 0))

        # 4. スクロール可能リスト領域
        self.scroll_frame = ctk.CTkScrollableFrame(self, fg_color="#ffffff")
        self.scroll_frame.pack(fill="both", expand=True, padx=16, pady=12)

        # 初期表示の描画
        self._render_list()

    def _switch_tab(self, mode: str):
        if self.current_mode == mode:
            return
        self.current_mode = mode
        if mode == "worst":
            self.btn_tab_worst.configure(fg_color="#ffffff", text_color="#0f172a", font=ctk.CTkFont(family=ctk_messagebox.DEFAULT_JP_FONT, size=13, weight="bold"))
            self.btn_tab_cat.configure(fg_color="#cbd5e1", text_color="#475569", font=ctk.CTkFont(family=ctk_messagebox.DEFAULT_JP_FONT, size=13, weight="normal"))
        else:
            self.btn_tab_worst.configure(fg_color="#cbd5e1", text_color="#475569", font=ctk.CTkFont(family=ctk_messagebox.DEFAULT_JP_FONT, size=13, weight="normal"))
            self.btn_tab_cat.configure(fg_color="#ffffff", text_color="#0f172a", font=ctk.CTkFont(family=ctk_messagebox.DEFAULT_JP_FONT, size=13, weight="bold"))
        self._render_list()

    def _render_list(self):
        # 既存ウィジェットのクリア
        for child in self.scroll_frame.winfo_children():
            child.destroy()

        if self.current_mode == "worst":
            sorted_items = sorted(DIALOG_CATALOG, key=lambda x: x["char_count"], reverse=True)
            self._render_items(sorted_items, show_rank=True)
        else:
            # カテゴリごとにグルーピング
            categories = sorted(list(set(x["category"] for x in DIALOG_CATALOG)))
            for cat in categories:
                cat_items = [x for x in DIALOG_CATALOG if x["category"] == cat]
                # カテゴリヘッダー
                chdr = ctk.CTkFrame(self.scroll_frame, fg_color="#f8fafc", corner_radius=4)
                chdr.pack(fill="x", padx=4, pady=(12, 4))
                ctk.CTkLabel(
                    chdr,
                    text=f"📁 {cat} ({len(cat_items)}件)",
                    font=ctk.CTkFont(family=ctk_messagebox.DEFAULT_JP_FONT, size=14, weight="bold"),
                    text_color="#1e293b",
                ).pack(anchor="w", padx=10, pady=6)
                self._render_items(cat_items, show_rank=False)

    def _render_items(self, items, show_rank: bool = False):
        font_family = ctk_messagebox.DEFAULT_JP_FONT

        for rank_idx, item in enumerate(items, 1):
            row_card = ctk.CTkFrame(self.scroll_frame, fg_color="#f8fafc", border_color="#e2e8f0", border_width=1, corner_radius=6)
            row_card.pack(fill="x", padx=4, pady=3)

            # 左側: 番号と文字数バッジ
            left_col = ctk.CTkFrame(row_card, fg_color="transparent", width=130)
            left_col.pack(side="left", padx=8, pady=8)

            no_text = f"#{item['id']:02d}"
            if show_rank:
                no_text = f"順位{rank_idx:02d} (#{item['id']:02d})"

            ctk.CTkLabel(
                left_col,
                text=no_text,
                font=ctk.CTkFont(family=font_family, size=12, weight="bold"),
                text_color="#0f172a",
            ).pack(anchor="w")

            char_cnt = item["char_count"]
            badge_color = "#dc2626" if char_cnt >= 120 else ("#d97706" if char_cnt >= 80 else "#475569")
            ctk.CTkLabel(
                left_col,
                text=f"{char_cnt} 文字",
                font=ctk.CTkFont(family=font_family, size=11, weight="bold"),
                text_color=badge_color,
            ).pack(anchor="w")

            # 中央: タイトル、呼び出し元、トリガー、本文抜粋
            mid_col = ctk.CTkFrame(row_card, fg_color="transparent")
            mid_col.pack(side="left", fill="x", expand=True, padx=8, pady=6)

            title_icon = "❌" if item.get("icon") == "error" else ("⚠️" if item.get("icon") == "warning" else ("❓" if item.get("icon") == "question" else "ℹ️"))
            hdr_line = f"{title_icon} {item['title']}"

            title_row = ctk.CTkFrame(mid_col, fg_color="transparent")
            title_row.pack(fill="x", anchor="w")

            ctk.CTkLabel(
                title_row,
                text=hdr_line,
                font=ctk.CTkFont(family=font_family, size=13, weight="bold"),
                text_color="#0f172a",
            ).pack(side="left")

            loc_text = f"{os.path.basename(item['file'])}:{item['line']}"
            ctk.CTkLabel(
                title_row,
                text=f"  [{loc_text}]",
                font=ctk.CTkFont(family=font_family, size=11),
                text_color="#64748b",
            ).pack(side="left")

            # トリガー概要
            ctk.CTkLabel(
                mid_col,
                text=f"契機: {item.get('trigger', '')}",
                font=ctk.CTkFont(family=font_family, size=11),
                text_color="#475569",
            ).pack(anchor="w", pady=(1, 2))

            # 本文抜粋
            preview_msg = item["message"].replace("\n", " ")
            if len(preview_msg) > 65:
                preview_msg = preview_msg[:65] + "..."
            ctk.CTkLabel(
                mid_col,
                text=f"本文: {preview_msg}",
                font=ctk.CTkFont(family=font_family, size=11),
                text_color="#64748b",
            ).pack(anchor="w")

            # 右側: プレビュー表示ボタン
            right_col = ctk.CTkFrame(row_card, fg_color="transparent")
            right_col.pack(side="right", padx=12, pady=8)

            ctk.CTkButton(
                right_col,
                text="表示テスト ▶",
                font=ctk.CTkFont(family=font_family, size=12, weight="bold"),
                width=110,
                height=32,
                fg_color="#0284c7",
                hover_color="#0369a1",
                text_color="#ffffff",
                command=lambda it=item: self._show_single_dialog(it),
            ).pack()

    def _show_single_dialog(self, item, on_close_callback=None):
        """単一ダイアログの実画面ポップアップ表示"""
        if item.get("is_custom_modal"):
            self._show_custom_modal(item, on_close_callback)
            return

        icon_type = item.get("icon", "info")
        dialog_type = item.get("type", "ok")
        if dialog_type == "yesno":
            dialog_type = "yes_no"
        yes_text = item.get("yes_text", "はい")
        no_text = item.get("no_text", "いいえ")
        ok_text = item.get("ok_text", "OK")
        header_text = item.get("header_text")

        # 共通CTKMessageBoxの実体生成 (wait_windowによりモーダル待機)
        dlg = ctk_messagebox.CTKMessageBox(
            title=item["title"],
            message=item["message"],
            icon_type=icon_type,
            dialog_type=dialog_type,
            parent=self,
            yes_text=yes_text,
            no_text=no_text,
            ok_text=ok_text,
            header_text=header_text,
            btn_primary_color=item.get("btn_primary_color"),
            btn_primary_hover=item.get("btn_primary_hover"),
        )

        # ダイアログが閉じられた後にコールバックを実行
        if on_close_callback:
            self.after(150, on_close_callback)

    def _show_custom_modal(self, item, on_close_callback=None):
        """個別独自モーダル（CTkToplevel）の忠実な再現表示"""
        modal_type = item.get("modal_type", "")
        top = ctk.CTkToplevel(self)
        top.title(item["title"])
        top.resizable(False, False)
        top.transient(self)

        font_family = ctk_messagebox.DEFAULT_JP_FONT
        hdr_font = ctk.CTkFont(family=font_family, size=ctk_messagebox.HEADER_FONT_SIZE, weight="bold")
        body_font = ctk.CTkFont(family=font_family, size=ctk_messagebox.BODY_FONT_SIZE)
        btn_font = ctk.CTkFont(family=font_family, size=ctk_messagebox.BUTTON_FONT_SIZE)

        def _close():
            top.destroy()

        top.protocol("WM_DELETE_WINDOW", _close)

        # モーダルタイプごとの専用画面サイズ・ヘッダー・ボタン設定
        if modal_type == "startup_prod_warning":
            top.geometry("560x280")
            ctk.CTkLabel(top, text="🔒 本番環境（PROD）の残存音声確認", font=hdr_font, text_color="#c62828").pack(padx=20, pady=(20, 10))
            ctk.CTkLabel(top, text=item["message"], font=body_font, text_color="#1f2937", justify="left", wraplength=500).pack(padx=20, pady=(0, 18))
            btn_f = ctk.CTkFrame(top, fg_color="transparent")
            btn_f.pack(pady=10)
            ctk.CTkButton(btn_f, text="残存音声を今すぐ完全削除", font=btn_font, fg_color="#c62828", hover_color="#b71c1c", width=190, height=34, command=_close).pack(side="left", padx=8)
            ctk.CTkButton(btn_f, text="そのまま起動（後で削除）", font=btn_font, fg_color="#e5e7eb", hover_color="#d1d5db", text_color="#374151", width=180, height=34, command=_close).pack(side="left", padx=8)

        elif modal_type == "connection_unverified":
            top.geometry("580x300")
            ctk.CTkLabel(top, text="⚠️ AI接続テスト未実施の警告", font=hdr_font, text_color="#d97706").pack(padx=20, pady=(20, 10))
            ctk.CTkLabel(top, text=item["message"], font=body_font, text_color="#1f2937", justify="left", wraplength=520).pack(padx=20, pady=(0, 18))
            btn_f = ctk.CTkFrame(top, fg_color="transparent")
            btn_f.pack(pady=10)
            ctk.CTkButton(btn_f, text="接続設定を確認する", font=btn_font, fg_color="#1565c0", hover_color="#0d47a1", width=150, height=34, command=_close).pack(side="left", padx=6)
            ctk.CTkButton(btn_f, text="録音を中止する", font=btn_font, fg_color="#fafafa", hover_color="#e0e0e0", text_color="#212121", width=120, height=34, command=_close).pack(side="left", padx=6)
            ctk.CTkButton(btn_f, text="注意して録音を続ける", font=btn_font, fg_color="#ef6c00", hover_color="#e65100", width=160, height=34, command=_close).pack(side="left", padx=6)

        elif modal_type == "unsaved_warning":
            top.geometry("520x250")
            ctk.CTkLabel(top, text="⚠️ 未コピーカルテの警告", font=hdr_font, text_color="#c62828").pack(padx=20, pady=(20, 10))
            ctk.CTkLabel(top, text=item["message"], font=body_font, text_color="#1f2937", justify="center", wraplength=460).pack(padx=20, pady=(0, 18))
            btn_f = ctk.CTkFrame(top, fg_color="transparent")
            btn_f.pack(pady=10)
            ctk.CTkButton(btn_f, text="破棄して録音開始", font=btn_font, fg_color="#c62828", hover_color="#b71c1c", width=150, height=34, command=_close).pack(side="left", padx=8)
            ctk.CTkButton(btn_f, text="キャンセル（カルテをコピー）", font=btn_font, fg_color="#1565c0", hover_color="#0d47a1", width=190, height=34, command=_close).pack(side="left", padx=8)

        elif modal_type == "recording_exit":
            top.geometry("460x200")
            ctk.CTkLabel(top, text="録音中の終了確認", font=hdr_font, text_color="#c62828").pack(padx=20, pady=(16, 6))
            ctk.CTkLabel(top, text=item["message"], font=body_font, text_color="#1f2937", justify="center", wraplength=440).pack(padx=20, pady=(0, 10))
            btn_f = ctk.CTkFrame(top, fg_color="transparent")
            btn_f.pack(pady=8)
            ctk.CTkButton(btn_f, text="録音を破棄して終了", font=btn_font, fg_color="#c62828", hover_color="#b71c1c", width=150, height=34, command=_close).pack(side="left", padx=8)
            ctk.CTkButton(btn_f, text="戻る（録音を継続）", font=btn_font, fg_color="#e5e7eb", hover_color="#d1d5db", text_color="#374151", width=150, height=34, command=_close).pack(side="left", padx=8)

        elif modal_type == "prod_exit_cleanup":
            top.geometry("520x260")
            ctk.CTkLabel(top, text="本番環境の録音クリーンアップ確認", font=hdr_font, text_color="#c62828").pack(padx=20, pady=(16, 8))
            ctk.CTkLabel(top, text=item["message"], font=body_font, text_color="#1f2937", justify="left", wraplength=480).pack(padx=20, pady=(0, 14))
            btn_f = ctk.CTkFrame(top, fg_color="transparent")
            btn_f.pack(pady=8)
            ctk.CTkButton(btn_f, text="残存音声をすべて完全削除して終了", font=btn_font, fg_color="#c62828", hover_color="#b71c1c", width=220, height=34, command=_close).pack(side="left", padx=6)
            ctk.CTkButton(btn_f, text="削除せず終了", font=btn_font, fg_color="#e5e7eb", hover_color="#d1d5db", text_color="#374151", width=100, height=34, command=_close).pack(side="left", padx=6)
            ctk.CTkButton(btn_f, text="戻る", font=btn_font, fg_color="#e5e7eb", hover_color="#d1d5db", text_color="#374151", width=70, height=34, command=_close).pack(side="left", padx=6)


        elif modal_type == "connection_result_success":
            top.geometry("540x340")
            ctk.CTkLabel(top, text="AI接続テスト結果", font=hdr_font, text_color="#2e7d32").pack(padx=20, pady=(20, 10))
            ctk.CTkLabel(top, text=item["message"], font=body_font, text_color="#1f2937", justify="left", wraplength=480).pack(padx=20, pady=(0, 18))
            btn_f = ctk.CTkFrame(top, fg_color="transparent")
            btn_f.pack(pady=10)
            ctk.CTkButton(btn_f, text="OK（設定を反映）", font=btn_font, fg_color="#1565c0", hover_color="#0d47a1", width=140, height=34, command=_close).pack()

        elif modal_type in ("connection_result_failure", "connection_result_timeout"):
            top.geometry("560x360")
            ctk.CTkLabel(top, text="AI接続テスト結果", font=hdr_font, text_color="#c62828").pack(padx=20, pady=(20, 10))
            ctk.CTkLabel(top, text=item["message"], font=body_font, text_color="#1f2937", justify="left", wraplength=500).pack(padx=20, pady=(0, 18))
            btn_f = ctk.CTkFrame(top, fg_color="transparent")
            btn_f.pack(pady=10)
            ctk.CTkButton(btn_f, text="閉じる", font=btn_font, fg_color="#1565c0", hover_color="#0d47a1", width=120, height=34, command=_close).pack()

        else:
            top.geometry("540x300")
            ctk.CTkLabel(top, text=f"⚠️ {item['title']}", font=hdr_font, text_color="#c62828", justify="center").pack(padx=20, pady=(20, 10))
            ctk.CTkLabel(top, text=item["message"], font=body_font, text_color="#1f2937", justify="center", wraplength=480).pack(padx=20, pady=(0, 18))
            btn_f = ctk.CTkFrame(top, fg_color="transparent")
            btn_f.pack(pady=10)
            ctk.CTkButton(btn_f, text="閉じる", font=btn_font, fg_color="#1565c0", hover_color="#0d47a1", width=120, height=34, command=_close).pack()

        # モーダル待機
        top.grab_set()
        top.wait_window(top)

        if on_close_callback:
            self.after(150, on_close_callback)

    # ----------------------------------------------------
    # 連続確認（スライドショーモード）
    # ----------------------------------------------------
    def _start_continuous_mode(self):
        self.continuous_mode = True
        self.continuous_index = 0
        if self.current_mode == "worst":
            self.continuous_list = sorted(DIALOG_CATALOG, key=lambda x: x["char_count"], reverse=True)
        else:
            self.continuous_list = list(DIALOG_CATALOG)

        self.btn_continuous.configure(state="disabled")
        self.btn_stop_continuous.configure(state="normal")
        self._show_next_in_continuous()

    def _stop_continuous_mode(self):
        self.continuous_mode = False
        self.btn_continuous.configure(state="normal")
        self.btn_stop_continuous.configure(state="disabled")
        self.lbl_status.configure(text="連続確認を中止しました。")

    def _show_next_in_continuous(self):
        if not self.continuous_mode:
            return

        if self.continuous_index >= len(self.continuous_list):
            self.lbl_status.configure(text="🎉 全ダイアログの確認が完了しました！")
            self._stop_continuous_mode()
            return

        item = self.continuous_list[self.continuous_index]
        cur_num = self.continuous_index + 1
        total = len(self.continuous_list)

        self.lbl_status.configure(
            text=f"連続確認中: [{cur_num} / {total}] #{item['id']:02d} {item['title']} ({item['char_count']}文字)"
        )

        def on_closed():
            if self.continuous_mode:
                self.continuous_index += 1
                self._show_next_in_continuous()

        self._show_single_dialog(item, on_close_callback=on_closed)


def main():
    app = DialogPreviewGalleryApp()
    app.mainloop()


if __name__ == "__main__":
    main()
