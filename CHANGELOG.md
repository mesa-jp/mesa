# MeSA (Medical SOAP Assistant) 変更履歴 (CHANGELOG)

---

## [v2.6.0-beta.1] - 2026-12-30 (Open Beta)

### 送信後の一時保持・タイムスタンプ聞き直し・SOAP 編集改善（ステップ 2）
- **送信後の暗号化音声一時保持と「極力残さない」終了確認（`session_soap_cache.py` / `audio_retention_policy.py` / `main.py`）**：
  - 「⚙ その他設定」の `送信後の音声の扱い` で **モード A（既定：`keep_until_confirm_or_exit`・一時保持＆聞き直し対応）** と **モード B（`delete_on_soap_receipt`・SOAP 表示直後に即時削除）** を切り替えられるようにしました（`app_settings.json` および設定エクスポート／インポート対応）。
  - モード A では送信済み音声の `.mesaenc`＋DEK をセッション中のみ一時保持し、一覧へ **`[送信済]`**（コピー後 **`[コピー済]`**、コピー後の手直しで **`[送信済]`** へ復帰）を表示します。テスト環境の `⚡ 音声を残して送信 (SOAP検証用)` は誤認防止のため **`[送信済・保持]` / `[コピー済・保持]`** として区別表示します。
  - 生成された SOAP 下書き（編集後を含む）およびタイムスタンプ対応表は **アプリ起動中の RAM 上のみ（最大 100 件・古い `[コピー済]` から優先解放）** で保持し、ディスクへテキスト保存しません。右ペイン上部には対象録音ラベル（`対象: MM/DD HH:MM (...)`）を 1 行表示し、未送信録音クリックや新規録音開始では右ペインの SOAP を維持します。
  - **無破壊な終了時確認＆一括削除**：通常終了時は「すべての終了確認を承諾するまで 1 ファイルも削除しない」設計とし、未送信本番録音＋モード A 送信済み音声が混在する場合は両件数をまとめて表示する統合モーダル、モード A 送信済みのみの場合は誤終了防止ダイアログを表示します（「戻る」選択時は削除 0 件、「削除して終了」選択時は `.mesaenc`＋DEK を一体破棄し、TEST 保持送信・外部音声は厳格に除外。ロック失敗時は Fail-Safe 警告）。
- **タイムスタンプ聞き直し機能（AmiVoice＋Amazon Bedrock 経路・`providers/timestamp_mapper.py` / `providers/amivoice_stt.py` / `providers/two_stage.py` / `main.py`）**：
  - AmiVoice 応答の単語時刻（`starttime` ms）から話者切替・無音ギャップ・長尺ターン境界で発話セグメントを生成し、Bedrock の参照番号 `[#N]` をローカルで左揃えタイムスタンプ **`[MM:SS]\t本文`**（60 分超 `[105:09]` 対応）へ変換・表示します。
  - 大学ノートのマージン罫線のような **幅 1px 縦罫線オーバーレイ** と折り返しインデント（ライト／ダーク自動追従・`Enter` 改行時の 0ms インデント維持）を実装しました。
  - `[MM:SS]` 単クリックで該当時刻の **約 1.5 秒手前** からオンメモリ復号再生します（ドラッグ選択は再生誤発火なし）。一覧で別の録音を選択していても、**必ず表示中 SOAP に紐づく元の録音を再生し、一覧選択も該当録音へ自動復帰**させる患者取り違え防止ガードを備えました。
  - 「クリップボードへコピー」ボタン・`Ctrl+C`・右クリック「コピー」の全コピー経路で行頭タイムスタンプ `[MM:SS]\t` を自動除去します（本文中の医療時刻 `10:30` 等は保護。画面内移動用の `Ctrl+X` のみタイムスタンプを保持）。
- **SOAP 編集・日本語 IME ショートカット改善と一覧同期の堅牢化（`text_edit_helper.py` / `main.py`）**：
  - Windows の日本語 IME ON・NumLock ON 環境でも `Ctrl+A / C / X / V / Z / Y` および右クリックメニュー（切り取り・コピー・貼り付け・すべて選択）が確実に動作するよう共通編集ヘルパーを新設し、API キー伏字欄（`*`）のコピー／切り取り抑止・貼り付け時改行除去も統一しました。
  - タイムスタンプ行頭での `BackSpace` / `Delete` 時に接頭辞断片を残さず自然に 1 塊で結合でき、`Ctrl+Z` 1 回でタイムスタンプとクリックリンクごと復元できるようにしました（別録音切替時は `edit_reset()` で別患者テキストの誤復元を防止）。
  - 新規録音追加・マイク切断緊急停止・削除・外観切替のすべての経路で一覧表示と内部パス配列を二重照合・自己修復する 3 層防御を導入し、送信直後の即時バッジ反映および行ズレ防止を徹底しました。

### 互換性・規約・テスト
- **利用規約 第 18 版（`open-beta-v18`）およびデータ保護仕様書 第 22 版へ改訂**：暗号化録音・一時ファイル廃止、モード A／モード B 保持方針と終了時確認削除、RAM 限定 SOAP キャッシュ、タイムスタンプ聞き直しを反映しました。旧版（`open-beta-v17`）からのアップデート時は初回起動時に自動で再同意画面が表示されます（`profiles.dat` v2 はそのまま継続利用可能、新規 pip 依存ライブラリゼロ）。
- 新設テスト（`test_text_edit_helper.py`・`test_step2b_timestamp_pipeline.py`・`test_step2c_session_cache_and_retention.py`・`test_step2d_timestamp_ui_and_clipboard.py`）を含め、**全 64 モジュール / 894 テスト**および `tools/check_secrets.py` で全件 PASS を確認しました。

---

## [v2.5.0-beta.1] - 2026-12-29 (Open Beta)

### ローカル音声の完全暗号化・一時ファイルゼロ化（ステップ 1）
- **オンザフライ暗号化コンテナ（`.mesaenc` Format v1 / `encrypted_audio_container.py`）**：録音中から約 3 秒チャンクごとに AES-256-GCM でオンザフライ暗号化・認証タグ付与して保存する形式へ全面刷新し、平文 `.wav` およびクラッシュ復旧用 `.meta` をディスクへ一切書き出さない構造にしました。
- **録音別 DEK の分離管理と同期破棄（`recording_key_store.py` / `audio_retention_policy.py`）**：録音 1 件ごとに一意な 256-bit 復号鍵（DEK）を Windows 資格情報マネージャー（`mesa_rec_dek:<32hex>`）へ分離保存し、手動削除・SOAP 受領後自動削除・終了時パージ・キャンセル・復旧破棄の全経路でファイルと DEK を同期破棄します。起動時には孤児 DEK の安全清掃（Fail-Closed）も実行します。
- **一時ファイル（`Temp/`）の完全廃止・オンメモリ処理化（`opus_encoder.py` / `audio_processor.py` / `mic_dialog_ctk.py`）**：
  - Ogg Opus 圧縮を `libopusenc` のコールバック API（`ope_encoder_create_callbacks`・`32 kbps / OPUS_APPLICATION_VOIP`）による完全オンメモリ処理へ移行しました。
  - テスト環境の非 PCM 外部音声変換（FFmpeg `pipe:1`・128 MiB / 120 秒上限）および 5 秒マイクテスト録音・確認再生もすべて完全オンメモリ化し、処理完了・停止時にバッファをベストエフォートで 0 埋め解放します。
- **クラッシュ復旧・状態バッジ分離と将来拡張の布石（`audio_provenance_validator.py` / `main.py`）**：アプリ生存中のマイク切断等（`[録音中断]`）と強制終了・電源断からの復旧（`[復旧]`）を `.mesaenc` 終端フレームフラグで厳密分離し、旧版 `.wav` は `[旧形式・未暗号化]` として互換読取・再生・削除に対応しました。将来のタイムスタンプジャンプ再生・一時保持モードを見据えた `play_from_seconds()` および `audio_retention_policy.py` 基盤も整備しています。

### 互換性・規約・テスト
- **利用規約（第17版）および `profiles.dat` v2 は変更なし**：今回は内部の暗号化・一時ファイル廃止による安全性強化であり、利用者から見た音声の取り扱い（通常送信後の自動削除・利用義務）は変わらないため、**利用規約は第17版を継続**します（再同意・設定移行不要）。暗号化・一時ファイル廃止の技術詳細は **データ保護仕様書（第21版）** をご参照ください。
- `requirements.txt` および PyInstaller 設定へ `cryptography==50.0.2`（既存同梱依存）を明示ピン留めしました。
- 新規暗号化・オンメモリ・保持ポリシーテスト（5 モジュール / 55 テスト）を含め、**全 60 モジュール / 859 テスト**および `tools/check_secrets.py` で回帰確認を実施（5 分間音声×20 回連続処理のメモリ残留検証も合格）。

---

## [v2.4.0-beta.1] - 2026-12-22 (Open Beta)

### ダークモード・外観テーマ対応（`ui_theme.py` 新設）
- **外観モード 3 択（システム連動／ライト／ダーク）**：「⚙ その他設定」に **「外観テーマ」** カードを追加し、`システムに合わせる（Windows 連動）`（既定）・`ライト`・`ダーク` を保存・即時切替できるようにしました。`app_settings.json` および API キー除外の設定エクスポート／インポート（`settings_transfer.py`）にも対応しています。
- **色定義の集中管理と臨床安全コントラスト（`ui_theme.py`）**：メイン画面・各設定ダイアログ・利用規約同意画面・`miniGUI`・共通メッセージボックスの全 9 GUI モジュールからハードコード色を撤去し、`(light, dark)` セマンティックトークン＋標準 `tk`/`ttk` 解決ヘルパーおよび `clam` 統一スタイルへ集約しました。暗所でも誤認しにくい本番（深緑）／テスト（深アンバー）ヘッダー、ダーク時 `miniGUI` 録音中の暗赤バッジ、利用規約 `quote_warn` の暗赤コールアウト、初期理念テキストの明色スレート等、主要配色で **WCAG AA（≥ 4.5:1）** を確保しています。
- **ダーク時ボタン視認性と操作ロックの統一**：ダークモード時の主ボタン（「選択した音声を送信」「クリップボードへコピー」「保存して閉じる」等）を眩しさを抑えた **「深色塗り＋明枠＋高コントラスト文字」** スタイルへ統一し、「🗑️ 削除」有効時の文字色も「● 録音開始」と同等の明度（`#fecaca`）へ揃えました。また送信中・録音中・再生中などで `state="disabled"` になった全ボタン（メイン画面・`miniGUI`）を統一の無彩色グレー＋細枠へ切り替え、押下可否を一目で識別できるようにしました。
- **OS テーマ動的追従と安全性**：Windows の外観切替（および「ダーク → システム連動」切替）を `AppearanceModeTracker.init_appearance_mode()` 同期と `_set_appearance_mode()` フックで即時反映し、`miniGUI` 単体動作時の追従・終了中／未生成時（`tk._default_root is None`）ガードも備えました。

### 残存 GUI・メイン画面のハードニング＆実運用改善
- **補助・ダイアログ・メイン画面の安全精査（Step 1〜2）**：`ctk_messagebox.py`、`ime_helper.py`、`mic_dialog_ctk.py`、`dict_dialog_ctk.py`、`prompt_dialog_ctk.py`、`profile_dialog_ctk.py`、`main.py` のモーダル `grab_set()` 復帰・タイマー破棄保護・Fail-Closed 読込エラー制御・本番バイナリでの `MESA_TEST_MODE` 遮断・Keyring 旧スロット清掃・テスト実行時の対象プロファイル ID 追跡・例外メッセージサニタイズを実施し、アプリ本体全ファイルのハードニングを完了しました。
- **Windows グローバルホットキー専用スレッド化（`hotkey_manager.py`）**：`MeSAHotkeyThread`（`PeekMessageW(..., PM_NOREMOVE)` によるキュー作成同期＋`GetMessageW` 専用ループ＋`PostThreadMessageW` コマンド連携）へ移行し、Tkinter 内部メッセージループとの競合による `Ctrl+Alt+R` / `Ctrl+Alt+M` の不発・取りこぼしを解消しました。
- **強制終了復旧音声の安全な確定署名・送信対応（`main.py`）**：起動時リカバリ（`RECOVERED_PROD` / `RECOVERED_TEST`）を医師の承認前に勝手に確定署名しない安全設計を維持しつつ、医師が送信を承認した後に `.meta` の HMAC 署名・環境一致・`lifecycle_st == RECOVERED` を厳格検証して通過した場合のみ `SafeWaveWriter.sign_existing_wav_file()` で確定署名し、一覧表示を即時更新したうえで送信できるようにしました。

### 互換性・テスト
- **`profiles.dat` v2 および利用規約（第17版）・データ保護仕様書（第20版）は変更なし**（`v2.3.1-beta.1` から再同意・設定移行なしでそのまま利用できます。新規 pip 依存ライブラリもゼロ）。
- 新規ダークモード回帰テスト（`tests/test_step3_dark_mode.py`）を含め、**全 55 モジュール / 804 テスト** で回帰確認を実施（`tools/check_secrets.py` 異常なし）。

---

## [v2.3.1-beta.1] - 2026-12-21 (Open Beta)

### セキュリティ・安全性・信頼性の包括ハードニング（第1弾〜第6弾）
外部レビューおよび全コード監査に基づき、実在バグ・Fail-Closed 抜け・レースコンディション・Windows 特有の一時ファイル残留リスクを包括的に解消しました（新規 pip 依存ライブラリゼロ、既存テスト含め **52 モジュール / 761 テスト** 全件パス）。

- **メモリ安全性・Windows 暗号化 API の堅牢化（`config_manager.py` / `audio_recorder.py` / `single_instance.py`）**
  - `dpapi_encrypt()` / `dpapi_decrypt()` における一時バッファ GC 解放リスク（Use-After-Free）を解消し、`CryptProtectData` / `CryptUnprotectData` / `LocalFree` の 64-bit `argtypes` / `restype` を明示定義（空バイト列 `b""` のラウンドトリップ含む）。
  - `SetThreadExecutionState` の `DWORD` 型定義、`CreateMutexW` 直前の `set_last_error(0)`、および `SingleInstanceLocker.acquire()` の二重呼び出し冪等ガードを追加。
- **録音・音声署名・Opus 変換・ファイル保全の不具合修正（`audio_recorder.py` / `safe_wave_writer.py` / `opus_encoder.py` / `audio_processor.py` / `audio_provenance_validator.py` / `storage_utils.py`）**
  - `stop_recording()` の停止順序を **①入力ストリーム停止・クローズ → ②終了状態確定 → ③録画フラグ解除・番兵投入 → ④ライター `join()`** へ修正し、フレーム取りこぼし・ステータス確定競合を解消。`join()` タイムアウト検知、リネーム失敗時の `filename` 整合、`int16(-32768)` オーバーフロー対策（`int32` 昇格）、一時ファイル削除リトライを追加。
  - `SafeWaveWriter.sign_existing_wav_file()` の MESA v2 `struct.pack` 引数不一致（100% 失敗していた実在バグ）を修正し、`env` 判定 Fail-Closed・既存 MESA チャンク上書き防止・奇数バイト PCM 拒否・`repair_wav_header()` の `fmt` 検証・4 GiB 上限ガードを追加。
  - `opus_encoder.py` のエラー時クリーンアップを **`ope_encoder_destroy()` 完了後のリトライ削除** へ修正し、Windows での一時 Opus ファイル残留を解消。`ope_encoder_drain()` 戻り値チェック、DLL ディレクトリハンドル保持、空 PCM 拒否、comments NULL チェック、不要な開発用探索パス整理を実施（日本語非 ASCII パスでの正常変換も実測確認済み）。
  - `audio_provenance_validator.py` で `fmt` チャンク・`data`〜`mesa` 厳格隣接一致検証（余剰バイト挿入を `TAMPERED` 検知）、PCM 本体内の偶然の `mesa` 誤検知回避、`current_env` の Fail-Closed 化を実施。
  - `audio_processor.py` で 512 MB 入力上限ガード、FFmpeg `-nostdin`/`DEVNULL`/`abspath`、一時ファイル削除リトライ＆警告サニタイズ、早期 return `error_code` と `main.py` `ALLOWED_CODES` 整合、汎用タイムアウト文言、固定システム指示の定数化を実施。
  - `storage_utils.py` で `os.replace()` 短時間リトライ、読み取り専用一時ファイルの `chmod` 再削除、`allow_nan=False`、ログサニタイズを実施。
- **ZDR プロバイダー・設定・認証保護・UI の堅牢化（`providers/` / `ai_client.py` / `model_catalog.py` / `settings_transfer.py` / `key_vault_manager.py` / `app_logger.py` / `app_paths.py` / `terms_consent.py` / `hotkey_manager.py` / `mini_gui_window_ctk.py` / `other_settings_dialog_ctk.py`）**
  - AmiVoice `/v1/nolog/recognize` 完全 URL 一致検証、空文字起こし検知統一、話者ラベル継承、タイムアウト／ネットワーク例外ラップ、`profileWords` 超過警告。
  - Bedrock `test_connection()` の `temperature` 省略、`refusal` / `model_context_window_exceeded` 停止理由マッピング、HTTP 400 / 入力長超過分類、`follow_redirects=False`。
  - Gemini `candidates` / `finish_reason`（`Enum` 対応）検証後の `response.text` 安全取得、`api_key`・ADC `refresh_token`/`client_secret` の実行時シークレット登録、エラー詳細サニタイズ、`model` 非空検証、`model_catalog.py` の `temperature` 有限値・範囲（0.0〜2.0）検証と空リストフォールバック、UTF-8 BOM 対応。
  - `PRODUCTION` 許可プロバイダ（`vertex_ai` / `amivoice_bedrock`）および `jp.*` モデルの保存・読込双方での一貫厳格化、`dictionary.enabled` 非 `bool` の安全側無効化、`app_settings.json` 異常回復時の旧エラー詳細クリア、例外メッセージからの生フルパス排除。
  - `settings_transfer.py`（UTF-8 BOM・再帰深さ上限・禁止キー拡張・事前読取検証）、`key_vault_manager.py`（`os.listdir` Fail-Closed・`DEGRADED_BACKUP_FAILED` 時の `active_key_info=None`・`winerror == 1168`・`math.isfinite`・`hmac.compare_digest`）、`providers/credentials.py`（孤立チャンク清掃・`WinVaultKeyring` 検証）、`app_logger.py`（Windows パス/URL エンコード秘匿・`unregister_secret` URL エンコード解除・ハンドラ再利用・`sys.stderr is None` 保護）。
  - `terms_consent.py` で規約ファイル不在・読込失敗時の同意不可 Fail-Closed 制御、`TermsViewerDialog` の条件付き再グラブ、UTF-8 BOM 対応、小型画面での高さクランプを実装。
  - `hotkey_manager.py` の `register()` 例外保護・`MAX_POLL_MESSAGES = 64` 上限、`mini_gui_window_ctk.py` の破棄後ガード・座標通知重複抑止（二重書込解消）・音量 `math.isfinite()` ガード、`other_settings_dialog_ctk.py` のメールコピー後タイマー解除＆`_close()` 統一・インポート後ホットキー状態更新・`.md` 関連付けなし（`WinError 1155`）時のメモ帳フォールバックを実装。
  - `app_paths.py` / `main.py` で本番ビルド（`sys.frozen`）時の `MESA_RECORDS_DIR` 環境変数バイパス遮断とドライブ相対パス拒否を追加。

### 互換性
- **`profiles.dat` v2 および利用規約（第17版）・データ保護仕様書（第20版）は変更なし**（`v2.3.0-beta.1` から再同意・設定移行なしでそのまま利用できます）。

---

## [v2.3.0-beta.1] - 2026-12-20 (Open Beta)

### 診察中・訪問診療向け UX アップデート（Phase 2B）
- **miniGUI 切替モード（`mini_gui_window_ctk.py`）**：左列「【録音コントロール】」見出し右端の **「ミニ表示」** ボタンから、電子カルテを圧迫しない小型ウィンドウ（別 `CTkToplevel`）へ切り替えられるようにしました。
  - **縦長コンパクト（3段・既定）** と **横長バー（1列）** の 2 レイアウトを設定でライブ切替でき、現在環境色（本番＝緑／テスト＝黄）・保存済み音声件数（`本番 X件 / テスト Y件`）・経過時間・リアルタイム音量バー（無音警告＝橙／過大＝赤）・`● 録音` / `■ 停止` / `↗ 戻す` を表示します。
  - 最前面固定（既定 ON）・前回表示座標の自動保存＆画面内補正に対応し、誤終了防止のため右上 **`×` ボタンはアプリ終了ではなく通常画面復帰** としました。訪問診療での連続録音運用に合わせ、録音終了時は自動で通常画面に戻しません。
- **グローバルショートカットキー（`hotkey_manager.py`）**：外部フック系ライブラリを使わず、Windows 標準 API（`RegisterHotKey` / `UnregisterHotKey` / `PeekMessageW`）のみで **録音開始／終了トグル（`Ctrl + Alt + R`・既定 ON）** および **miniGUI 切替（`Ctrl + Alt + M`・既定 ON）** に対応しました（他アプリと競合しても起動を妨げず状態表示・通知）。
- **「⚙ その他設定」ダイアログ＆設定バックアップ（`other_settings_dialog_ctk.py` / `settings_transfer.py`）**：左列「【各種設定】」の 5 個目ボタンとして新設し、ショートカット個別 ON/OFF・登録状態表示、miniGUI レイアウト／最前面固定、**API キー除外の設定エクスポート／インポート**（対象：プロンプト・補助辞書・許可リスト化した一般設定のみ。禁止キー検知＆インポート前確認ダイアログ付き）、サポートリンク（`ログフォルダを開く` / `公式サイトを開く` / `ライセンス通知を開く`）、`© MZCMYK`・連絡先メール（`mailto:` 不使用＋ワンクリック `[コピー]`）を集約しました。
- **左下フッターリンク整理**：法的文言「利用規約・免責事項」を維持しつつ **`公式サイト`** リンクを追加した 2 段表示へ整理しました。

### セキュリティ・互換性・CI 基盤
- **CI 常設シークレット検査ゲート（`tools/check_secrets.py`）**：標準ライブラリのみで API キー各種（Google / Bedrock `ABSK` / AWS / Anthropic / OpenAI / GitHub / AmiVoice `u=`・素の 32〜128 桁 hex）を検査し、検出値をマスク出力する自動ゲートを GitHub Actions へ組み込みました（先行反映済み）。
- **既存設定との後方互換性**：新設定は `app_settings.json` への任意キー追加のみのため、**`profiles.dat` v2 および利用規約（第17版）・データ保護仕様書（第20版）は変更なし**（不要な再同意や設定移行は発生しません）。新規 pip 依存ライブラリもゼロです。

---

## [v2.2.0-beta.1] - 2026-12-20 (Open Beta)

### 国内 ZDR 2 段階接続（AmiVoice nolog ＋ Amazon Bedrock 東京/`jp.*`）の新設
- **プロバイダー基盤の刷新（`providers/`）**：従来の Google 一体型（Google AI Studio / Vertex AI）に加え、音声認識（STT）→ SOAP 生成（LLM）の 2 段階パイプライン（`TwoStageSoapProvider`）を新設しました（将来のオンプレミス LAN 接続や院内中継ゲートウェイ増設にも対応できる共通契約設計、新規 pip 依存ライブラリゼロ）。
- **AmiVoice Cloud Platform（`/v1/nolog/recognize`）連携**：医療向けエンジン（`-a-medical`）・ログ保存なしエンドポイント強制固定（Fail-Closed）・話者分離（`segmenterProperties=useDiarizer=1`、UI で ON/OFF 切替可）・補助辞書 JSON の URL エンコード `profileWords` 自動動的変換（サーバー非保存）を実装しました。
- **Amazon Bedrock Runtime（東京 `ap-northeast-1` / `jp.*`）連携**：データ保持設定（「設定 → データ保持なし」）が適用される標準 `bedrock-runtime` エンドポイントおよび日本国内クロスリージョン推論プロファイル（`jp.*` プレフィックス、既定 `jp.anthropic.claude-sonnet-4-6`）に強制固定し、短期（12 時間）/ 長期共通の Bearer API キーに対応しました。
- **Claude 向けシステムプロンプト優越性の構造化**：Bedrock 送信時に `<system_policy priority="highest" override_user="strict">`・`<user_formatting_preferences priority="low">`・`<transcript>` の XML 階層で権限境界を分離し、システム指示と競合するユーザー指示への耐性を強化しました（Gemini 側の固定システムプロンプト本文は不変）。
- **送信中 3 段階進捗表示**：2 段階プロバイダー利用時は `[1/3] Ogg Opus 圧縮` → `[2/3] AmiVoice (nolog) 文字起こし` → `[3/3] Amazon Bedrock (東京/JP) SOAP 下書き生成` と段階表示するようにしました。
- **2 系統接続テスト・エラー切り分け強化**：接続テスト時に AmiVoice（無音 0.2 秒疎通・無料枠消費ゼロ・`code="o"` 正常扱い）と Amazon Bedrock の双方を一括検証して原因を切り分け表示し、送信時 `401` 検知で未確認状態へ自動リセットするようにしました。またプロファイル複製時の API キー表示を常時伏字（`*`）に固定しました。

### 資格情報保護・設定ファイル版数（`profiles.dat` v2）・文書改訂
- **Windows 資格情報マネージャーの長尺キー自動分割保存**：Amazon Bedrock 短期キー（約 1,300 文字超）が Windows `CredWrite` 1 エントリ上限（2,560 バイト）を超える問題に対応するため、2 鍵（`:stt` / `:llm`）管理および長尺キーの 900 文字単位自動分割保存・復元（欠損時 Fail-Closed）・ロールバック・一括削除を実装しました。
- **ログ・UI の機密マスク強化**：`PrivacySanitizingFilter` へ Amazon Bedrock（`ABSK...`）・AWS・AmiVoice キーのパターンおよび実行時完全一致スクラバーを追加しました。
- **`profiles.dat` v2 化（`MESA_DAT\x02`）**：旧版 `v1`（`v2.1.1-beta.1` 以前）の設定ファイルはそのまま読み込みつつ保存時は `v2` で書き出し、旧版で誤って開いた際に破損ではなく `UNSUPPORTED_VERSION` として原本を安全保護するようにしました。未対応バージョン案内には公式ホームページ URL（`https://mesa-jp.github.io/`）を追記しました。
- **配布文書・規約・カタログの更新**：利用規約を **第17版（`open-beta-v17`）**、データ保護仕様書を **第20版** へ改訂（アップデート初回起動時に再同意画面が表示されます）。`model_catalog.json` の疎通確認メモへ `Bedrock(東京/JP): Sonnet 4.6` を反映しました。

---

## [v2.1.1-beta.1] - 2026-12-15 (Open Beta)

### 運用方針・不正利用監視（人手確認・ZDR）リスクに伴う文書・規約改訂
- **Open Beta 現版での実臨床データ取り扱い見直し**：Google Cloud Vertex AI の標準オンライン契約（クレジットカード払い）では、モデル学習不使用であっても不正利用監視（Abuse Monitoring）の一時保管（最大 30〜90 日の記載）および海外拠点含む人手確認の対象となり得る点を再評価しました。必ずしも厳密な ZDR（非保持）自体が唯一の法的要件となるわけではありませんが、Google 側の標準枠組みでは人手確認や越境アクセスを確実に断つ手段がオプトアウト（ZDR 適用）契約となるため、人手確認や不要なデータ残存を回避できる新本番接続方式（国内ノーログ音声認識＋国内 ZDR クラウド LLM・閉鎖 LAN オンプレミス等）の検証・実装が完了するまで、Open Beta 現版も原則「模擬音声・非 PHI での機能検証専用」として運用方針を明確化しました。
- **法人・正規代理店契約時の例外補足**：法人・医療機関等が Google Cloud の正規代理店等を通じて個別に不正利用監視のオプトアウト（ZDR 適用）契約を取得し、組織規程・安全条件を満たして利用する場合は例外的に国内 Vertex AI 本番環境を運用できる余地についても規約・仕様書へ明記しました。
- **配布文書・利用規約の更新**：利用規約を **第16版（`open-beta-v16`）**、データ保護仕様書を **第19版** へ改訂（`v2.1.0-beta.1` からのアップデート起動時には再同意画面が表示されます）。

### 医療安全・操作性改善・アイコン刷新
- **SOAP 表示内の要確認箇所カラーハイライト＆件数バッジ**：聞き取り不明瞭箇所を促す表記（`（不明瞭部分あり要確認）` 等、`不明瞭` / `要確認` / `聞き取り困難` の 2 段階検出。※`詳細不明` は除外）を背景色・文字色でハイライト表示し、見出し右端に `⚠️ 要確認箇所: N 件` を表示するようにしました（編集に自動追従し、クリップボードコピーは純粋テキストのみ）。
- **録音中の連続 5 秒無音・マイクミュート警告**：録音開始または無音継続から連続 5.0 秒間ピーク音量 `0.003` 未満が続いた場合、録音は継続したまま音量バー下に「音声が入力されていません（ミュート・マイク選択を確認）」警告を表示するようにしました。
- **アプリアイコン刷新**：タスクバーや小サイズ表示での視認性向上のため、下部の `MeSA` 文字を省いたシンボル単体版（v6 ベクター描画）へ更新しました。

### 配布基盤・開発者向け整備
- **GitHub Actions 自動ビルド＆Draft Release 化・CycloneDX SBOM**：`.github/workflows/build-and-release.yml` および `tools/generate_sbom.py` を整備し、タグ連携での単体テスト・PyInstaller ビルド・ZIP／SHA-256／CycloneDX v1.6 SBOM 生成・Draft Release 作成を自動化しました。
- **Python ソース直接起動の整備**：`README.md` 第7節へ `.py` 直接起動・テスト・ビルド手順を追記し、`run_mesa.bat` を `MESA_VENV` / `.venv` / `.venv_build` 安全検出かつ文字化け防止の純粋 ASCII＋CRLF 仕様へ刷新しました。
- **公開リポジトリ整理**：開発確認用ギャラリー補助スクリプト（`tools/preview_dialogs_gallery.py` / `tools/run_preview_dialogs.bat`）を公開リポジトリから除外しました。

---

## [v2.1.0-beta.1] - 2026-12-12 (Open Beta)

### プロンプト・モデル制御
- **システム指示（System Instruction）の分離と `Candidate_06` 採用**：`system_instruction` をユーザー入力と分離して渡し、Open Beta 用システム指示として `Candidate_06`（音声にない情報の推測補完抑制、患者発言と医師判断の区別、聞き取れたが一部不明瞭な箇所への `（不明瞭部分あり要確認）` 付記等）を組み込み。
- **既定モデルの更新と `temperature` 世代別制御**：テスト環境・本番環境の新規作成時既定モデルを `gemini-3.8-flash` に更新し、`model_catalog.json` に基づいて 3.5 世代以前は `temperature=0.0`、3.6 世代以降（`3.8` / `4-hydrogen` 等）・未掲載モデル・カタログ異常時の確認後送信では `temperature` を指定しない方式に対応。
- **モデル選択 UI・疎通確認メモ・混雑エラー案内・別モデル自動切替通知**：AI 接続設定のモデル欄を候補選択＋手書き自由入力の両対応とし、設定画面左下に疎通確認済みモデル一覧を表示。`503`（混雑）や `404` 等の主要エラー時はエラー番号を先頭に日本語案内を表示し、`response.model_version` が設定モデルと異なる場合は設定値を自動上書きせず警告ダイアログおよびヘッダの紫色「別モデル動作中」表示で通知。

### 認証・利用規約・ドキュメント整備
- **Vertex AI（ADC）認証切れ回復案内**：ADC トークン失効・削除時のエラー表示と接続設定への再認証案内を追加し、安全のため接続確認状態を未確認へ戻す制御を強化（`authorized_user` 形式限定）。
- **初回起動時の利用規約同意画面**：全文スクロール可能な同意画面を実装し、`app_settings.json` へ同意版数（`open-beta-v15`）・日時のみを保存（未同意時はクリーン終了）。メイン画面左下から再確認可能。
- **配布ドキュメントの Open Beta 刷新**：利用規約第15版、データ保護仕様書第18版、`README.md`、`SETUP_GUIDE.txt`、`docs/USER_MANUAL.md`、および `build.bat` を Open Beta 向けに整備。

---

## [v2.0.0-beta.1] - 2026-11-25 (Closed Beta)

- CustomTkinter UI 刷新、Python 3.14 + `libopusenc` による Ogg Opus 圧縮（LGPL 依存排除）、`MESA v2` HMAC 音声出自署名、Windows DPAPI / 資格情報マネージャー分離保管、`google-genai` SDK 移行、Closed Beta 配布基盤を整備。

---

## [v1.0.1-beta] - 2026-10-14

### セキュリティ・データ管理
- **多重起動防止機能（単一インスタンス制御）**: Windows カーネル Mutex を用いた排他ロックを初期化最上流で取得し、プロセスの二重起動を防止。
- **PROD 音声の自動パージ対応**: 本番環境（PROD）の録音音声について、アプリ正常終了時および次回起動時に自動削除する保護機能を追加。
- **接続監査ログの追加**: 音声送信時に、接続先エンドポイント、モデル名、処理時間、削除結果などをログ（`logs/app.log`）に出力。
- **未送信 PROD 音声の終了時保護**: 未送信の PROD 音声が残っている状態でウィンドウを終了しようとした際、安全確認ダイアログを表示。

### 操作性・不具合修正
- **コピー完了通知の軽量化**: クリップボードへのコピー完了通知をモーダルダイアログからボタン上の表示切り替えに変更。
- **カルテ下書き（SOAP）の保護改善**: 未コピー保護フラグを整理し、送信中止案内などのシステムテキスト表示後の操作性を改善。
- **認証情報入力 UI の刷新**: 設定画面のプロジェクト ID 表示切替（フラットな「表示 / 隠す」ボタン）および API キー入力欄のスタイルを改善。
- **新規プロファイル作成時のテスト修正**: TEST 環境の設定画面で、新規プロファイル作成直後に API キー接続テストが正しく完了するように修正。
- **コンソール画面のポップアップ抑止**: Vertex AI（本番環境）接続時に、認証ヘルパーの黒いコンソール画面が一瞬表示される現象を完全非表示化。
- **画面表示の視認性向上**:
  - メイン画面ヘッダーに環境種別、プロファイル名、プロバイダー、リージョン、モデル名、接続ステータスを一覧表示。
  - プロファイル管理一覧の左端に認証状態を示すステータスドット（`🟢` / `🟡` / `🔴` / `⚪`）を表示。

### 注意喚起の追加
- **ハルシネーション免責事項の常時表示**: AI 生成 SOAP 表示エリア直下に、医師による確認・推敲を促す注意喚起ラベルを明瞭に表示。
- **環境不一致時の課金注意**: TEST 環境の音声を PROD 環境へ送信する際の従量課金注意メッセージを追加。

---

## [v1.0.0-beta] - 2026-10-11

- **MeSA 初回ベータ版を公開**:
  - デスクトップでの音声録音および Gemini API 連携による SOAP カルテ下書き自動生成に対応。
  - 用語辞書置換（医薬品名・施設名等）、プロンプト編集機能を実装。
  - Windows 資格情報マネージャー（Keyring）による API キーの暗号化保管に対応。
  - Windows 向けマルチ解像度アプリアイコンと基本 UI を整備。
