# MeSA データ保護・セキュリティ・プライバシー仕様書 (Data Privacy & Security Policy)

- **文書ID**: `MESA-POL-SEC-001`
- **版数**: 第22版（Open Beta 適用版）
- **策定日**: 2026年11月8日（Closed Beta 第17版は配布アーカイブおよび Git 履歴に保全）
- **最終改訂日**: 2026年12月30日
- **対象製品**: MeSA (Medical SOAP Assistant) Open Beta 版（Windows デスクトップアプリケーション）
- **関連文書**: [`USER_TERMS_AND_DISCLAIMER.md`](USER_TERMS_AND_DISCLAIMER.md)（第18版・Open Beta 契約条件） ／ [`README.md`](../README.md) ／ [`SETUP_GUIDE.txt`](../SETUP_GUIDE.txt)

> [!IMPORTANT]
> **本書の位置づけ（利用規約との役割分担）**
> 本書は、MeSA が音声・設定・認証情報および生成テキストをどのように保存・暗号化・保護・送信・削除するかについての**技術仕様、外部 AI 側データ取扱い事実、未確認事項、および現実的な限界**を説明する文書です。
> 利用条件・禁止事項・医師による最終確認責任・SaMD に関する留保および免責条項は、[`USER_TERMS_AND_DISCLAIMER.md`](USER_TERMS_AND_DISCLAIMER.md)（第18版）を正本とします。
> **本書は各外部 AI サービス提供元による個別承認・適合保証、または法律上・安全上の完全性を保証するものではありません。**

---

## 1. 適用範囲と動作モード区分（テスト環境／本番環境）

MeSA は利用者の Windows PC 上で動作するローカルクライアントであり、**開発元が管理する中継サーバー、クラウドストレージ（GCS / S3 等）、患者データベース、および電子カルテ連携機能は一切持ちません**。音声データおよび文字起こしテキストは、利用者自身の認証設定を用いて選択した外部 AI サービスへ直接送信されます。

| 動作モード | 接続先・認証方式 | リージョン制約 | 入力できるデータ・用途 | 主な機能制限・補足 |
|---|---|---|---|---|
| **テスト環境** | Google AI Studio（API キー）<br>Vertex AI（ADC 認証）<br>AmiVoice (nolog) + Amazon Bedrock（2鍵 API キー） | AI Studio：指定不可（処理国非固定）<br>Vertex AI：`global` を含むリージョン選択可<br>AmiVoice + Bedrock：東京 `ap-northeast-1` / `jp.*` 固定 | **100% 架空のシナリオ・模擬会話・合成音声等のみ**<br>（※実患者情報・要配慮個人情報・第三者の無承諾肉声は禁止） | 検証用の音声保持送信（`⚡ 音声を残して送信 (SOAP検証用)`）および外部音声送信（`📁 外部音声ファイルを選択して送信`）を使用可能。AI Studio は無料で手軽に検証開始可。 |
| **本番環境**<br>（国内限定） | **① AmiVoice (nolog) + Amazon Bedrock**（2鍵 API キー）<br>**② Vertex AI**（ADC 認証） | **① 東京（`ap-northeast-1`）かつ国内推論プロファイル（`jp.*`）固定**<br>**② 国内リージョン（東京 `asia-northeast1` ／ 大阪 `asia-northeast2`）限定** | **①**：AWS コンソールで「データ保持なし（ZDR）」を設定し、利用規約・所属機関規定を満たす前提での検証・事務補助利用<br>**②**：法人／正規代理店経由で個別に Abuse Monitoring オプトアウト〔ZDR〕契約を締結した組織の運用（※標準オンライン契約では模擬会話・検証専用） | 通常送信のみ。送信後の音声は既定のモード A（一時保持・聞き直し対応／通常終了時に自動削除）または設定によるモード B（画面表示直後に自動削除）で `.mesaenc`＋DEK を破棄。外部音声送信および検証用音声保持機能は無効。 |

---

## 2. 端末内の4つの保存領域と保護区分

端末内に保存されるデータは、保存場所と保護方式によって以下の4領域に分かれます。
**現行版では、録音開始から確認再生・Ogg Opus 圧縮・AI 送信・削除、および 5 秒マイクテスト・外部音声変換に至るまで、平文の `.wav` や一時 `.ogg` ファイルをディスク（SSD）へ 1 バイトも書き出さない構造**としています。

### 2.1 `%LOCALAPPDATA%\MedicalSOAPAssistant\`（暗号化録音・設定・ログ領域）
Windows の現在ログオンユーザー配下（`%LOCALAPPDATA%\MedicalSOAPAssistant\`）に保存されます。録音本体はアプリ側で **オンザフライ AES-256-GCM 暗号化（`.mesaenc`）** されますが、設定ファイル・ログ等は平文であるため、OS アカウント管理および BitLocker 等の端末側保護が引き続き前提となります。

| 相対パス | 内容と目的 | 外部送信 | 保持・削除タイミング |
|---|---|---:|---|
| `records/*.mesaenc` | **オンザフライ暗号化録音コンテナ（Format v1 / AES-256-GCM）**。16kHz モノラル 16-bit PCM を約 3 秒チャンクごとに専用スレッドで暗号化・認証タグ付与して追記。固定ヘッダ（48B：`rec_id`・環境タグ `PROD`/`TEST` 等）の SHA-256 ハッシュ・連番・終了フラグを全フレームの AAD に結合し、改ざん・順序入替・環境すり替えを検知。 | ファイル自体は非送信（メモリ上で復号・Ogg Opus 圧縮して内容のみ送信） | **モード A（既定）**：通常送信後もアプリ起動中のみ一時保持（`[送信済]`/`[コピー済]`）し、通常終了時に `.mesaenc` と対応 DEK を自動削除（端末に極力残さない設計）。<br>**モード B**：画面表示成功直後に `.mesaenc` と DEK を一体削除。送信失敗・中断・テスト用保持送信では保持（録音キャンセル時は即時削除＋DEK 破棄）。 |
| `records/*.wav` / `*.meta`<br>（旧版互換・読取専用） | `v2.4.0-beta.1` 以前で録音された未暗号化 WAV（末尾 `MESA v2` HMAC 署名）および復旧メタデータ。**現行版の新規録音では一切生成されません**。一覧には `[旧形式・未暗号化]` と明示されます。 | 同上 | 互換再生・送信・手動／自動削除に対応（削除時は `.wav` と `.meta` を削除）。 |
| `Temp/` | **現行版では一時音声ファイル（`temp_opus_*.ogg` / `conv_audio_*.wav` / `test_temp_mic_*.wav`）を一切生成しません**（Ogg Opus 圧縮・FFmpeg 外部音声変換 `pipe:1`・5 秒マイクテストはいずれも完全オンメモリ処理）。 | — | 旧版クラッシュ由来の残骸がある場合のみ、起動時クリーンアップで削除を試行。 |
| `config/soap_instructions.txt` | 利用者が設定した追加の記録形式・要約指示（ユーザープロンプト）。 | **送信** | 明示的な変更・削除まで永続保持。 |
| `config/dictionary.json` | 登録した専門用語辞書データ（表記・よみ・分類・有効状態）。 | 有効かつ登録ありの場合のみ整形文を送信（AmiVoice利用時は `profileWords` として都度送信・サーバー非保存） | 同上。 |
| `config/app_settings.json` | 音声入力デバイス、外観モード（システム連動／ライト／ダーク）、**送信後の音声保持モード**（`audio_retention_mode`：既定 `keep_until_confirm_or_exit`〔モード A〕／`delete_on_soap_receipt`〔モード B〕）、診察日時付加設定、鍵初期化状態、接続テスト履歴、および**利用規約同意記録**（`terms_consent`：同意有無・版数・日時のみ。氏名やメールアドレス等の個人情報は非保存）。 | **非送信** | 同上。削除・破損時は安全側（未同意・既定値）として再確認を行う。 |
| `logs/app.log`（`.1`〜`.3`） | 動作ログ・監査ログ（`RotatingFileHandler`：1MB × 最大3世代、`PrivacySanitizingFilter` 適用。Google・AWS・Bedrock `ABSK...`・AmiVoice キーのパターンおよび実行時完全一致マスクを実施）。指定モデル、応答モデル識別子（`actual_model`）、`temperature` 指定有無、孤児鍵清掃件数、利用規約同意・終了イベント等を記録。 | **非送信** | ローテーション保存。音声・DEK・SOAP 本文を意図的に出力しない設計だが、**エラー文言等に対するマスキングの100%完全性は保証されない**。 |

### 2.2 Windows DPAPI 保護ファイル（接続設定）
- **`config/profiles.dat` / `config/profiles.dat.bak`**（マジックヘッダ `MESA_DAT\x02` / `v2` 形式）：接続プロファイル設定（環境区分、プロバイダ、モデル識別子、リージョン、GCP プロジェクト ID、STT エンジン・話者分離設定、`credential_ref` 等）を Windows Data Protection API（`CryptProtectData`）で暗号化して保存します。API キーの生値は含みません。復号できるのは同一 Windows ログオンユーザーのみで、破損時は上書きせず送信を遮断します。
- **版数互換性**：旧版 `v1`（`MESA_DAT\x01`）および `v2`（`MESA_DAT\x02`）の双方を読み込み可能で、保存時は `v2` で書き出します。旧版（`v2.1.1-beta.1` 以前）で `v2` ファイルを開いた場合は `UNSUPPORTED_VERSION` として原本を上書きせず安全に保護されます。

### 2.3 Windows 資格情報マネージャー（OS 資格情報ストア）
`%LOCALAPPDATA%` の**外側**にある OS 管理領域（「Windows 資格情報」→「汎用資格情報」、サービス名 `MedicalSOAPAssistant`）に保存されます。Windows 標準の `WinVaultKeyring` 以外のバックエンドは Fail-Closed で拒否します。

- **録音ファイル単位のデータ暗号化鍵（DEK）**（アカウント：`mesa_rec_dek:<32文字hexのrec_id>`）：**外部非送信**。録音ごとに一意な 256-bit ランダム鍵を生成し、`rec_id` および録音環境（`PROD` / `TEST`）と紐づけて保存（書込直後の読み戻し検証付き）。ファイル削除・送信後自動削除・キャンセル・終了時パージの各経路で `.mesaenc` 削除と同期して即座に破棄します。また起動時に `advapi32.CredEnumerateW` を用いて `mesa_rec_dek:<32hex>` に厳密一致するエントリのみを照合し、対応する `.mesaenc` が存在しない孤児 DEK を安全に自動清掃します（`cred_*` や `mesa_audio_vault_*`、他アプリ資格情報には一切触れず、`records/` 読取障害時は 1 件も削除せず中断）。
- **Google AI Studio API キー**（アカウント：`cred_*`）：HTTPS ヘッダ経由で Google へ送信。
- **AmiVoice API キー / Amazon Bedrock API キー**（アカウント：`cred_*:stt` / `cred_*:llm`）：それぞれ AmiVoice（`Authorization: Bearer`）および Amazon Bedrock（`Authorization: Bearer`）へ送信。Windows 資格情報マネージャーの 1 エントリ上限（`CredWrite` 2,560 バイト）を超える長尺キー（Amazon Bedrock 12 時間短期キー等）は、自動的に 900 文字単位のチャンク（`:part0`, `:part1`, ...）へ分割して安全に保存・復元・一括削除されます。
- ※API キーは `%LOCALAPPDATA%` フォルダを削除しただけでは OS 側に残存するため、破棄時はアプリ内の接続設定画面または資格情報マネージャーから削除する必要があります。
- **旧版 WAV 向け音声出自検証 HMAC 鍵**（アカウント：`mesa_audio_vault_primary` / `backup`）：**外部非送信**（API キーおよび DEK とは完全に分離）。旧 `.wav` の改ざん検証互換のため維持しています。

### 2.4 Google Cloud ADC（Vertex AI 用認証・MeSA 管理外）
Vertex AI の認証には、MeSA 独自のパスワード保存ではなく Google Cloud CLI 等が生成する **Application Default Credentials（ADC）** を使用します（`GOOGLE_APPLICATION_CREDENTIALS`、`CLOUDSDK_CONFIG`、または `%APPDATA%\gcloud\application_default_credentials.json`）。

- MeSA は**対話ログイン由来の `authorized_user` 形式のみ**を受け入れ、サービスアカウント秘密鍵 JSON の利用は拒否します（Fail-Closed）。
- Google Workspace / Cloud Identity 等の組織ポリシーが適用される環境では、セッション有効期限（既定 16 時間等）によるトークン失効が発生し得ます。送信時に ADC の失効・未認証を検知した場合、MeSA は接続設定の再確認を促すエラーを表示し、本番環境・テスト環境双方の Vertex AI 接続確認状態を未確認へ戻します。

---

## 3. 録音から送信・削除までのデータフロー（ディスク平文ゼロ構成）

```mermaid
flowchart TD
    S1["1. オンザフライ暗号化録音\n16kHz モノラル PCM → 別スレッドで約3秒ごとに\nAES-256-GCM 暗号化 → records/*.mesaenc\n（DEK は Windows 資格情報マネージャーへ分離保存）"] --> S2["2. 送信前オンメモリ復号・検証\nDEK 取得・全フレーム認証タグ/連番/環境照合\n（平文 PCM は RAM 上の bytearray のみ）"]
    S2 --> S3["3. 完全オンメモリ圧縮\nlibopusenc コールバック API (32kbps / VOIP)\n→ RAM 上で Ogg Opus 生成（Temp/ 書込みゼロ）\n※テスト外部非PCMのみ FFmpeg pipe:1 でオンメモリ展開"]
    S3 -->|"A: 一体型 (Vertex AI / AI Studio)\nHTTPS Base64 音声"| S4A["4A. Google AI 送信\nmodels.generate_content"]
    S3 -->|"B: 国内ZDR 2段階型\nHTTPS multipart 音声 + profileWords"| S4B1["4B-1. AmiVoice (/v1/nolog/recognize)\n医療エンジン・話者分離文字起こし"]
    S4B1 -->|"文字起こしテキストのみ\n(音声非送信 / 保持時は[#n]付与)"| S4B2["4B-2. Amazon Bedrock Runtime\n(ap-northeast-1 / jp.* / Converse API)"]
    S4A --> S5["5. 応答・モデル検証\nfinish_reason == STOP / text 検証"]
    S4B2 --> S5
    S5 --> S6["6. SOAP 画面表示・RAM セッションキャッシュ\nメモリ上のみ保持（上限100件・ディスク非保存）\n※AmiVoice+Bedrock保持時は[MM:SS]聞き直し対応"]
    S6 -->|"モードA(既定): 通常終了時\nモードB: 画面表示直後"| S7["7. 元ファイル＋DEK 同期破棄＆RAM解放\nrecords/*.mesaenc 削除 → 対応 DEK 即時破棄\n（※ロック等で削除失敗時は DEK を保全し残存警告）"]
    S3 -.->|"finally 節"| S8["オンメモリ平文 PCM バッファの\nベストエフォート 0 埋め解放"]
```

> [!NOTE]
> **データ送信・処理に関する重要な技術的事実**
> 1. **ディスク上への平文・一時音声ファイル非生成**：録音本体は `.mesaenc`（AES-256-GCM）として保存され、送信時の Ogg Opus 圧縮（`libopusenc` `ope_encoder_create_callbacks`・`32 kbps` / `OPUS_APPLICATION_VOIP`）、テスト環境での外部非 PCM 音声の FFmpeg 変換（`pipe:1` 標準出力ストリーミング・上限 128 MiB・タイムアウト強制終了）、およびマイク設定画面の 5 秒テスト録音・再生はすべて **メモリ上で完結し、`Temp/` へ一時音声ファイルを 1 バイトも書き出しません**。
> 2. **音声データの送信先**：復号した非圧縮 PCM は送信されず、メモリ上で Ogg Opus に圧縮したバイト列のみが選択した接続先（Google AI、または AmiVoice `/v1/nolog/recognize`）へ TLS/HTTPS で送信されます。AmiVoice + Bedrock 経路では、Amazon Bedrock へは**文字起こしテキストのみ**が送信され、音声バイナリは送信されません。
> 3. **クラウドファイル事前保存 API（Google Files API / S3 / GCS 等）は不使用です**：ただし、事前保存 API を使わないこと自体は提供元側の一時保持がないことを自動保証するものではなく、各サービスの ZDR / ノーログ条件の確認が必要です。

---

## 4. 外部 AI へ送信される情報・送信されない情報

### 4.1 送信される情報（`audio_processor.py` / `ai_client.py` / `providers/` 確認済み仕様）
- **音声データ**：オンメモリ生成した `audio/ogg`（32 kbps VOIP。Google 経路は Base64 インライン送信、AmiVoice 経路は `multipart/form-data`・固定ファイル名 `audio.ogg` で `/v1/nolog/recognize` へ送信）。
- **システムプロンプト**：Open Beta 採用版（`Candidate_06` 凍結文字列）を独立したシステム指示欄（Google: `system_instruction`、Bedrock: `system`）として固定設定。Amazon Bedrock（Claude）送信時は、ユーザー設定との権限境界を明確化するため `<system_policy priority="highest" override_user="strict">` / `<user_formatting_preferences priority="low">` / `<transcript>` の XML 階層でラップして送信します。なお、**AmiVoice＋Bedrock 経路かつ送信後に音声を保持するケース（モード A・テスト用保持送信・外部音声）に限り**、AmiVoice の単語時刻（`starttime`）からローカルで分割した発話セグメントへ `[#1]`, `[#2]`, ... の連番を付与し、`<system_policy>` 末尾へ発話番号付与ルールを追記します（モード B 即時削除時および Google 経路では追記しません）。
- **ユーザー指示プロンプト**：`config/soap_instructions.txt` の内容。
- **専門用語辞書情報（条件付き）**：辞書機能が有効かつ登録語が存在する場合のみ、LLM 向け整形テキストをユーザー指示末尾に結合して送信します。さらに AmiVoice + Bedrock 経路では、登録語句と読み方を URL エンコードした `profileWords` パラメータへ自動変換して AmiVoice リクエストへ動的付与します（AmiVoice サーバー側のユーザー辞書へは保存されません）。
- **生成制御パラメータ・モデル指定**：
  - 接続プロファイルのモデル識別子。
  - `temperature`：同梱カタログ `model_catalog.json` に基づき、`jp.anthropic.claude-sonnet-4-6` および `Gemini 3.5` 世代以前の掲載モデルでは `0.0` を指定、`Gemini 3.6` 世代以降・未掲載モデル・カタログ破損時の承諾後送信では非指定（`None`）とします。
  - **応答モデルの確認**：Google 経路では `response.model_version` を照合し、設定モデルと異なる場合は自動上書きせず警告表示でお知らせします。Bedrock 経路では `stopReason`（`end_turn` → `STOP`、`max_tokens` → `MAX_TOKENS` 等）を共通終了コードへ正規化して完了検証を行います。
- **認証資格情報**：各プロバイダーの API キー（HTTP `Authorization` / `x-goog-api-key` ヘッダ）または Vertex AI の ADC OAuth トークン。

### 4.2 明示的に送信されない情報（ローカル完結）
- 暗号化コンテナ `.mesaenc` 本体、DEK、旧 `.wav` ファイル本体、音声ファイル名・ローカルパス、診察日時（受信後にローカルで画面先頭へ付加）、`profiles.dat`、`app_settings.json`、`logs/app.log`、HMAC メタデータ、`APP_VERSION`（ただし、Python SDK / `httpx` の通信層が生成する標準 User-Agent や TCP/IP 接続情報は除きます）。

---

## 5. 外部 AI 側のデータ取扱い・保持・地域条件（2026年12月確認基準）

現行 MeSA（`requirements.txt`：`google-genai==2.31.0`）は、AI Studio・Vertex AI のいずれに対しても開発者向けログ保存を制御する `store` パラメータを送信していません（`store=False` を必須の安全対策とは位置づけていません）。`store` 引数を渡さないことは Google 側での保持が一切ないことを意味せず、以下の公式仕様が適用されます。

### 5.1 Google AI Studio / Gemini Developer API（テスト環境専用）
| 区分 | モデル学習・製品改善 | 人手レビュー | データ保持・ログ保存（`2026-12-10` 確認） | 処理地域・禁止事項 |
|---|---|---|---|---|
| **無料枠（`Unpaid Services`）**<br>※`Contributor Tier` 含む | **利用される** | アカウント等を切り離したうえで**人手閲覧・注記の対象** | 無料枠は製品改善用データ処理の対象（開発者向け Project Logs 保管機能は非対象）。 | 処理国非固定。**個人情報・機微情報・機密情報の送信は規約で禁止**。 |
| **有料枠（`Paid Services`）**<br>※API キー所属 GCP に有効な Cloud Billing 紐付け時 | **利用されない**（DPA 適用） | 通常レビューなし。**ただし Abuse Monitoring で疑義検知時は認定担当者が確認し得る** | **① 不正利用監視（Abuse Monitoring）**：`Prompts` / `Contextual Information` / `Output` を **55日間** 保持（※送信した Ogg 音声バイナリ自体が同じ 55日保持・直接聴取の対象となるかは公開資料から未確認）。<br>**② 開発者向け Logs & Datasets**：`2026-10-26` 以降作成の Paid プロジェクトは `generateContent` 既定値が **`store=true`（55日保持、Dataset 保存時は期限なし／共有時は無料枠条件）**。AI Studio の Settings で無効化可能だが、**Settings 無効化後も Abuse Monitoring や一時キャッシュは停止しない**。 | Google 設備所在国で一時処理・キャッシュされ得る（日本国内限定保証なし）。臨床診療・医療助言等は規約の `Use Restrictions` で制限。 |

### 5.2 Google Cloud Vertex AI（本番環境・テスト環境）
| 項目 | 確認済み公式仕様（`2026-12-10` 確認） | 留意事項・未確認境界 |
|---|---|---|
| **モデル学習** | 顧客の事前許可または指示なく顧客データを AI/ML モデルの学習に使用しない（Service Specific Terms / CDPA）。 | 学習非利用であっても、下記の安全監視ログ・暗黙キャッシュにより完全なゼロ保持は自動成立しない。 |
| **安全監視・一時ログ（Abuse Monitoring）** | 違反検知時に確認目的でプロンプト・応答を一時保存し得ます（公開資料系統により選択リージョン内で最大 30日または 90日の記載、かつ海外含む Google 担当者による人手確認対象となり得ます）。 | **一般のオンライン契約（クレカ払い）では原則有効であり、人手確認・国外アクセス対象となるリスクを排除できません。** Google 側で人手確認をなくす手段は法人・正規代理店経由の個別データ非保存（ZDR オプトアウト）契約となるため、未取得の標準契約では実患者データを投入しないでください。インライン音声バイナリの保持範囲細部は未確認。 |
| **暗黙的キャッシュ（Implicit Cache）** | 応答高速化のためプロジェクト分離された一時キャッシュ（最大 24 時間で自動削除、学習非利用）が既定で動作し得る。 | ZDR 要件を厳格に求める場合は利用者側プロジェクト／組織でのキャッシュ無効化設定（`disableCache` 等）が必要。 |
| **リージョンと国内処理** | **`asia-northeast1`（東京）**：Gemini 標準リージョンおよび Data Residency（保管・ML 処理）対応として明記。<br>**`asia-northeast2`（大阪）**：本番環境で選択可だが、モデル・世代により標準提供外でエラーとなる場合がある。<br>**`global`**（テスト環境のみ選択可）：高可用性ルーティングのため**日本国内処理・Data Residency 非保証**。 | 実際の可用モデルおよび東京・大阪間での提供状況は Google 側の展開状況に依存。 |
| **医療・臨床制限の留保** | Google Cloud Service Specific Terms `20(e) Healthcare Restrictions` は臨床目的・専門的医療助言代替等を制限（非臨床研究・スケジュール・事務処理等は制限外と補足）。 | 医師が診察録音から作成する下書き補助が同条項とどう整理されるかについて、Google の個別解釈・包括承認は未取得（残余リスクとして利用規約第4条・第6条で明示）。 |

### 5.3 AmiVoice Cloud Platform（`/v1/nolog/recognize`）および Amazon Bedrock（東京 / `jp.*`）（`2026-12-23` 確認）
| 項目 | 確認済み仕様・実装強制条件 | 留意事項・未確認境界 |
|---|---|---|
| **AmiVoice 音声認識（ログ保存なし）** | MeSA は接続先を `https://acp-api.amivoice.com/v1/nolog/recognize`（医療エンジン `-a-medical`・話者分離 `segmenterProperties=useDiarizer=1`）に強制固定し、ログ保存あり URL への接続をコード上で拒否します。公式サービス仕様上、音声認識処理は AWS の日本国内データセンターに限定され（国外転送なし）、ISMS（ISO/IEC 27001）・プライバシーマークを取得済みです。AmiVoice API SLA 2.11 により、ログ保存なしプランでは音声データ・認識結果ログはサーバーに保存されず、研究開発・品質向上（学習）にも使用されません。 | サーバー動作ログ（通信メタ情報等）は SLA 2.10 に基づき最低 3 ヶ月保持されます。補助辞書の `profileWords` は都度送信されサーバー側へ保存されません。 |
| **Amazon Bedrock Runtime（標準窓口固定）** | MeSA は `https://bedrock-runtime.ap-northeast-1.amazonaws.com`（東京リージョン）に強制固定し、データ保持設定が独立している `bedrock-mantle` エンドポイントは使用しません。 | 利用者自身が AWS コンソールの Amazon Bedrock「設定」から標準エンドポイントの **「データ保持なし（ZDR）」** を有効化しておくことが前提となります。 |
| **日本国内推論プロファイル（`jp.*` 強制）** | モデル ID は `jp.` プレフィックス（東京・大阪の日本国内クロスリージョン推論プロファイル）のみを許可し、`global.` 等を事前拒否します（Fail-Closed）。 | `2026-12-19` 実測では、東京リージョンの公式 `jp.` Claude 8 モデルのうち、標準アカウント＋データ保持なしで疎通確認できたのは **`jp.anthropic.claude-sonnet-4-6`** です（他モデルはアカウント利用制限 403 や未提供 404）。初回のみ AWS コンソールから Anthropic ユースケース詳細フォームの提出が必要です。 |
| **学習非利用・認証キー管理** | AWS データ保護方針により、顧客のプロンプト・応答はモデル学習に使用されません。MeSA は短期（12 時間）および長期の Bedrock API キー（Bearer トークン）双方に対応します。 | 短期キーは 12 時間で失効するため、期限切れ時は AWS コンソールで再発行のうえ MeSA 接続設定で更新が必要です。 |

---

## 6. ローカル暗号化・復旧・メモリ揮発・削除仕様と現実的な限界

1. **オンザフライ暗号化と鍵分離による保護（`.mesaenc` Format v1）**：
   - 録音音声は録音開始直後から約 3 秒チャンクごとに AES-256-GCM で暗号化され、`records/*.mesaenc` へ書き出されます。各録音に固有の 256-bit DEK は Windows 資格情報マネージャーへ分離保存され、同一 Windows ログオンユーザー以外（および鍵破棄後の同一端末）からは復号できません。
   - **異常終了・録音中断の明確な区別**：アプリ生存中のマイク切断・入力オーバーフロー等は終端認証フレームの `is_interrupted=1` により **`[録音中断]`**、強制終了・電源断等で終端フレーム（`is_final=1`）が書かれなかった録音は起動時に末尾半端バイトを安全に切り詰めたうえで **`[復旧]`** として一覧表示します（偽の正常終了フラグは生成しません）。0 フレームの空クラッシュファイルは起動時に DEK ごと自動破棄します。
   - **旧 `.wav` の互換扱い**：`v2.4.0-beta.1` 以前から残存している旧 `.wav` ファイルは一覧に **`[旧形式・未暗号化]`** と明示し、確認再生・送信・削除の読取専用互換のみを維持します。
2. **送信後の音声保持モード（モード A／モード B）・終了時自動削除と「ファイル＋DEK」の同期破棄**：
   - 「⚙ その他設定」の `audio_retention_mode` により、通常送信（正常応答 `finish_reason == STOP` かつ画面挿入成功後）の扱いを 2 方式から選択できます（モード A → B へ途中で切り替えても、すでに一時保持中の録音は即削除せず次回送信から即時削除を適用）。
     - **モード A（既定・`keep_until_confirm_or_exit`：一時保持・聞き直し対応）**：送信成功後もセッション中のみ `.mesaenc`＋DEK を保持し、一覧へ `[送信済]`（コピー後は `[コピー済]`、コピー後の再編集で `[送信済]` へ復帰）を表示します（※テスト環境の `⚡ 音声を残して送信 (SOAP検証用)` は誤認防止のため **`[送信済・保持]` / `[コピー済・保持]`** として区別表示します）。通常終了時は **すべての終了確認を承諾するまで 1 ファイルも削除しない無破壊設計** のもと、以下の順序で安全に自動削除し、**端末に極力残さない設計**としています：
       1. 送信中ブロック・録音中破棄確認（現行維持）
       2. 未コピーの SOAP 下書きがある場合は件数付きで警告確認
       3. **残存音声の終了確認（誤終了防止）**：
          - 未送信の本番録音が残っている場合は、未送信の本番録音とモード A 一時保持音声の件数をまとめて表示する終了確認モーダルを表示します。
          - 未送信の本番録音がなく、モード A で通常送信した一時保持音声のみが残っている場合は、「カルテ作成済みの音声（N 件）を削除して終了します。よろしいですか？」の確認ダイアログを表示します。
          - いずれの確認でも **「戻る」を選択した場合は 1 ファイルも削除せず作業画面へ戻ります**。
       4. **「削除して終了」承諾後の一体削除**：対象音声（モード A 通常送信の本番・テスト音声および未送信の本番録音）を `.mesaenc`＋DEK 一体で削除します（※テスト環境の明示的な `⚡ 音声を残して送信 (SOAP検証用)` および外部音声ファイルは自動削除対象から厳格に除外）。ファイルロック等で失敗した場合は DEK を先に消さず整合保全し、残存リスク警告モーダル（「戻る（再試行）」／「リスクを承諾して終了」）を表示（Fail-Safe）。
       5. 終了処理（`_finalize_and_destroy()`）でメモリキャッシュを全消去。
     - **モード B（`delete_on_soap_receipt`：即時削除）**：SOAP 下書きをメイン画面へ挿入した直後に `records/*.mesaenc` を削除し、削除成功を確認した直後に対応する DEK を Windows 資格情報マネージャーから即座に破棄します（手動削除・終了時本番パージ・録音キャンセルでも同様に両方破棄）。
   - 挿入失敗・通信エラー・送信キャンセル・他アプリによるファイルロック時は `.mesaenc`・DEK ともに削除せず保持します（ロックによる削除失敗時に DEK だけを先に消して復号不能化する事故を防止）。
3. **セッション中メモリ専用 SOAP キャッシュ（`session_soap_cache.py`）**：
   - 送信済み録音ごとの SOAP 下書き（医師の手直し後を含む）・タイムスタンプ対応表・状態（`sent` / `copied`）は **アプリ起動中の RAM 上のみ** で保持し、ディスクへテキストファイル・DB として一切書き出しません。
   - メモリ肥大防止のため保持上限を **100 件** とし、超過時は古い `[コピー済]` エントリから優先解放して未コピー作業中データを保護します。手動削除時は対象エントリの即時破棄＋右ペインクリア、アプリ通常終了時は `clear()` による全解放（強制終了時はプロセス終了と同時に RAM から自然消失）を行います。
4. **タイムスタンプ聞き直し機能（AmiVoice＋Bedrock 経路）と患者取り違え防止**：
   - AmiVoice 応答の単語単位 `starttime` (ms) をもとに、話者切替・無音ギャップ（1.2 秒）・長尺ターン境界で発話セグメントを分割し、`[#1]` 形式で Bedrock へ渡したのち、ローカルで有効な発話番号のみを左揃えタイムスタンプ `[MM:SS]\t本文`（＋1px 縦罫線オーバーレイ、60 分超 `[105:09]` 対応）へ変換します（存在しない番号や時刻欠損セグメントへの参照は無害に除去）。
   - タイムスタンプを単クリックすると該当時刻の 1.5 秒手前からオンメモリ復号再生します。一覧で別の録音（未送信録音等）を選択している状態でも、**必ず現在表示中の SOAP に紐づく元の録音ファイルを再生し、一覧の選択も該当録音へ自動復帰**させることで患者取り違えを防ぎます。
   - 「クリップボードへコピー」ボタン・`Ctrl+C`・右クリック「コピー」のすべてのコピー経路で、行頭の `[MM:SS]\t` 接頭辞を自動除去します（本文中の医療時刻 `10:30` 等は保護。画面内での行移動に使う `Ctrl+X` のみタイムスタンプを保持）。
5. **現実的な安全境界・物理消去の限界（必ずご理解ください）**：
   - 本暗号化・オンメモリ化・終了時自動削除の主目的は、**「ディスク（SSD）上に平文音声・一時音声・SOAP テキストを 1 バイトも書かないこと」および「通常終了時の自動削除＋鍵破棄により端末に極力残さないこと」** にあります。
   - 強制終了・電源断や他ソフトによるロック等で自動削除が完了しなかった場合は暗号化済み `.mesaenc` が残存し得るため、次回起動時の警告確認や手動削除が必要です。
   - 確認再生や送信処理でメモリ（RAM）上に展開した平文 PCM バッファ（`bytearray` / NumPy 配列）は、再生停止（`sd.stop()` 完了後）および送信終了時の `finally` 節でベストエフォートのゼロ埋め解放を行いますが、**Python / OS レベルのメモリコピー、OS のページファイル（スワップ）・ハイバネーションファイル、クリップボード履歴、画面キャプチャ、および Windows 資格情報マネージャー削除後・NTFS 論理削除後の SSD 物理セル（ウェアレベリング等）の 100% 物理完全消去までは保証しません**。
   - そのため、Windows アカウント分離・強固なログイン認証・画面ロック・BitLocker 等の端末側ディスク暗号化は引き続き不可欠です。

---

## 7. 責任分界モデルおよび誤送信・障害時の対応

| 区分 | 主な担当範囲と責任 |
|---|---|
| **利用者（医師・医療機関）** | テスト環境への実患者音声・PII 非投入／本番環境での国内リージョン・ZDR 設定（Bedrock「データ保持なし」または Vertex AI オプトアウト契約）・組織規定・医療法規遵守／生成された SOAP 下書きと記憶・メモとの照合確定／各外部サービスの課金・認証・キー管理／端末の OS・BitLocker 等の暗号化・物理セキュリティ管理。 |
| **MeSA 開発者** | ローカル完結アーキテクチャ・送信最小化・オンザフライ AES-256-GCM 暗号化（`.mesaenc`）／一時音声ファイルゼロ化／DPAPI（`v2`）／Fail-Closed（`nolog`・`ap-northeast-1`・`jp.*`・国内限定）の実装維持／ソースコード上確認できる挙動および公開一次資料に基づく既知リスク・限界の誠実な開示。 |
| **外部 AI 提供元（アドバンスト・メディア / AWS / Anthropic / Google）** | 各 API のインフラ運用、通信・保管暗号化、モデル更新・ルーティング、ノーログ・ZDR・Abuse Monitoring・Data Residency の規約通りの提供。 |

### 誤入力・誤送信・鍵漏洩時の緊急対応（非 PHI 原則）
1. **即時停止**：録音・送信作業を直ちに中止し、送信前であればアプリを終了またはファイルを安全に削除（DEK も同時破棄）してください。
2. **認証情報の即時無効化**：キーや認証情報の漏洩疑いがある場合は、AmiVoice マイページ・AWS コンソール（Bedrock API キー）・Google AI Studio で対象キーを削除・無効化するか、Vertex AI 環境で `gcloud auth application-default revoke` を実行してください。
3. **外部送信済みデータの回収不能性**：MeSA には送信済み API リクエストを取り消す機能がなく、開発者も外部サービス側の処理・保持データを閲覧・回収・削除できません。端末側ファイルの削除によっても送信済みデータは削除されません。
4. **不具合・インシデント連絡時の絶対禁止事項**：開発者への連絡や Issue 報告等に、**患者情報、実音声、SOAP 本文、生ログ全文、スクリーンショット（内容が映るもの）、API キー、認証情報を絶対に添付・記載しないでください**。

---

## 8. 参考公式資料および改訂履歴

### 主な参考一次資料
- 株式会社アドバンスト・メディア「AmiVoice API サービス仕様 / 利用規約・SLA」: `https://docs.amivoice.com/amivoice-api/manual/specification` / `https://docs.amivoice.com/amivoice-api/legal/`
- Amazon Web Services「Amazon Bedrock Data Protection / Cross-Region Inference」: `https://docs.aws.amazon.com/bedrock/latest/userguide/data-protection.html` / `https://docs.aws.amazon.com/bedrock/latest/userguide/inference-profiles.html`
- Google「Gemini API Additional Terms of Service」: `https://ai.google.dev/gemini-api/terms`
- Google「Google APIs Terms of Service」: `https://developers.google.com/terms`
- Google「Generative AI Prohibited Use Policy」: `https://policies.google.com/terms/generative-ai/use-policy`
- Google「Data Processing Addendum for Products Where Google is a Data Processor」: `https://business.safety.google/processorterms/`
- Google「Gemini API Usage Policies / Abuse monitoring」: `https://ai.google.dev/gemini-api/docs/usage-policies`
- Google「Gemini API Logs and datasets」/「Data logging and sharing」: `https://ai.google.dev/gemini-api/docs/logs-datasets` / `https://ai.google.dev/gemini-api/docs/logs-policy`
- Google「Gemini API Billing」/「Deprecations」/「Changelog」: `https://ai.google.dev/gemini-api/docs/billing` / `https://ai.google.dev/gemini-api/docs/deprecations` / `https://ai.google.dev/gemini-api/docs/changelog`
- Google Cloud「Terms of Service」/「Service Specific Terms」/「Cloud Data Processing Addendum」: `https://cloud.google.com/terms` / `https://cloud.google.com/terms/service-terms` / `https://cloud.google.com/terms/data-processing-addendum`
- Google Cloud「Vertex AI Data governance / Data residency / Locations」: `https://cloud.google.com/vertex-ai/generative-ai/docs/data-governance` / `https://cloud.google.com/vertex-ai/generative-ai/docs/data-residency` / `https://cloud.google.com/vertex-ai/generative-ai/docs/learn/locations`
- Google Cloud「Application Default Credentials」/「Session length」: `https://cloud.google.com/docs/authentication/application-default-credentials` / `https://cloud.google.com/architecture/identity/session-length`
- 個人情報保護委員会「個人情報の保護に関する法律についてのガイドライン」: `https://www.ppc.go.jp/personalinfo/legal/`

### 改訂履歴

| 版数 | 改訂日 | 主な改訂内容 |
|---|---|---|
| 第1版〜第17版 | 2026-11-08 〜 2026-11-23 | Closed Beta（v2.0.0-beta.1）向け策定・改訂（Git 履歴および配布アーカイブに保全）。 |
| **第18版** | **2026-12-12** | **Open Beta 適用版**：Closed Beta 固有手順を削除し、利用規約第15版と役割分離。テスト環境／本番環境、Vertex AI / ADC、モデル識別・`temperature` 制御、Google 公式資料（2026-12-10 再確認）を反映。 |
| **第19版** | **2026-12-15** | **不正利用監視（Abuse Monitoring）リスク再評価・運用区分見直し**：Vertex AI 標準オンライン契約の Abuse Monitoring リスクを明記し、利用規約第16版と整合。 |
| **第20版** | **2026-12-19** | **国内 ZDR 2 段階接続（AmiVoice nolog ＋ Amazon Bedrock 東京/`jp.*`）および `profiles.dat` v2 反映**：AmiVoice `/v1/nolog/recognize` ＋ Amazon Bedrock 東京/`jp.*`、長尺キー自動分割保存、`profiles.dat` v2 化、Claude 向け XML 階層送信仕様を追記（利用規約第17版と整合）。 |
| **第21版** | **2026-12-29** | **ローカル音声のオンザフライ完全暗号化（`.mesaenc` Format v1）および一時音声ファイル全廃（完全オンメモリ化）を反映**：録音中の約 3 秒チャンク AES-256-GCM 暗号化、録音ごとの DEK 分離保管（Windows 資格情報マネージャー `mesa_rec_dek:<rec_id>`）と削除時同期破棄・起動時孤児清掃、`libopusenc` コールバック API（32 kbps / VOIP）および FFmpeg `pipe:1`・5 秒マイクテストの完全オンメモリ化（`Temp/` 書込みゼロ）、`[録音中断]`/`[復旧]`/`[旧形式・未暗号化]` 区分、RAM・OS スワップ・SSD 物理セル等の現実的限界の明記、および AmiVoice 国内データセンター・ISMS/Pマーク公式仕様を追記。 |
| **第22版** | **2026-12-30** | **送信後一時保持（モード A）・終了時自動削除・RAM セッションキャッシュ・タイムスタンプ聞き直し仕様を反映（利用規約第18版と整合）**：既定モード A（`keep_until_confirm_or_exit`：通常終了時に `.mesaenc`＋DEK を自動削除し端末に極力残さない設計）とモード B（`delete_on_soap_receipt`：表示直後即時削除）の切替、RAM 専用セッションキャッシュ（上限 100 件・`[コピー済]` 優先解放・ディスク非保存）、終了時自動削除シーケンス（TEST `keep_audio`・外部音声の除外およびロック時 Fail-Safe 警告）、および AmiVoice 単語時刻分割・Bedrock `[#n]` 紐づけ・左揃えタイムスタンプ聞き直し（患者取り違え防止の元録音固定再生・全コピー経路での自動除去）を追記。 |
