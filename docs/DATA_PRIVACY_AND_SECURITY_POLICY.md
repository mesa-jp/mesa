# MeSA データ保護・セキュリティ・プライバシー仕様書 (Data Privacy & Security Policy)

- **文書ID**: `MESA-POL-SEC-001`
- **版数**: 第19版（Open Beta 適用版）
- **策定日**: 2026年11月8日（Closed Beta 第17版は配布アーカイブおよび Git 履歴に保全）
- **最終改訂日**: 2026年12月15日
- **対象製品**: MeSA (Medical SOAP Assistant) Open Beta 版（Windows デスクトップアプリケーション）
- **関連文書**: [`USER_TERMS_AND_DISCLAIMER.md`](USER_TERMS_AND_DISCLAIMER.md)（第16版・Open Beta 契約条件） ／ [`README.md`](../README.md) ／ [`SETUP_GUIDE.txt`](../SETUP_GUIDE.txt)

> [!IMPORTANT]
> **本書の位置づけ（利用規約との役割分担）**
> 本書は、MeSA が音声・設定・認証情報および生成テキストをどのように保存・保護・送信・削除するかについての**技術仕様、外部 AI 側データ取扱い事実、未確認事項、および限界**を説明する文書です。
> 利用条件・禁止事項・医師による最終確認責任・SaMD に関する留保および免責条項は、[`USER_TERMS_AND_DISCLAIMER.md`](USER_TERMS_AND_DISCLAIMER.md)（第16版）を正本とします。
> **本書は Google による個別承認・適合保証、または法律上・安全上の完全性を保証するものではありません。**

---

## 1. 適用範囲と動作モード区分（テスト環境／本番環境）

MeSA は利用者の Windows PC 上で動作するローカルクライアントであり、**開発元が管理する中継サーバー、クラウドストレージ（GCS 等）、患者データベース、および電子カルテ連携機能は一切持ちません**。音声データは利用者自身の認証設定を用いて Google の AI サービスへ直接送信されます。

| 動作モード | 接続先・認証方式 | リージョン制約 | 入力できるデータ・用途 | 主な機能制限・補足 |
|---|---|---|---|---|
| **テスト環境** | Google AI Studio（API キー）<br>または Vertex AI（ADC 認証） | AI Studio：指定不可（処理国非固定）<br>Vertex AI：`global` を含むリージョン選択可 | **100% 架空のシナリオ・模擬会話・合成音声等のみ**<br>（※実患者情報・要配慮個人情報・第三者の無承諾肉声は禁止） | 検証用の音声保持送信（`⚡ 音声を残して送信 (SOAP検証用)`）および外部音声送信（`📁 外部音声ファイルを選択して送信`）を使用可能。 |
| **本番環境** | Vertex AI（ADC 認証）のみ | **国内リージョン（東京 `asia-northeast1` ／ 大阪 `asia-northeast2`）にアプリ側で制限** | **標準オンライン契約では模擬会話・合成音声等による検証専用（実臨床・実患者データ投入不可）**<br>（※法人／正規代理店経由で個別に Abuse Monitoring オプトアウト〔ZDR〕契約を締結し、利用規約第4条〜第6条および所属機関規定を満たす組織の責任下での運用を除く） | 通常送信のみ（下書き受信後に元録音 WAV の自動削除を試行）。外部音声送信および検証用音声保持機能は無効。人手確認・不要保管を回避できる新本番経路を別途検証中。 |

---

## 2. 端末内の4つの保存領域と保護区分

端末内に保存されるデータは、保存場所と保護方式によって以下の4領域に分かれます。

### 2.1 `%LOCALAPPDATA%\MedicalSOAPAssistant\`（平文ファイル・設定・ログ領域）
Windows の現在ログオンユーザー配下（`%LOCALAPPDATA%\MedicalSOAPAssistant\`）に保存されます。アプリ独自のファイル暗号化は施されていないため、OS アカウント管理および BitLocker 等の端末側保護が前提となります。

| 相対パス | 内容と目的 | 外部送信 | 保持・削除タイミング |
|---|---|---:|---|
| `records/*.wav` | 録音された非圧縮音声（16kHz モノラル 16-bit PCM）。末尾に改ざん・すり替え検知用 `MESA v2` HMAC 署名チャンクを付加。 | ファイル自体は非送信（圧縮後内容を送信） | 通常送信の画面表示成功後に削除を試行。送信失敗・中断時や検証用保持モードでは端末に残存。 |
| `records/*.meta` | 録音中の異常終了から復旧した音声に付随する復旧用メタデータ（JSON）。 | **非送信** | 通常の録音停止時に削除。復旧音声で送信成功時は対応 WAV とともに削除を試行。 |
| `Temp/temp_opus_*.ogg` | API 送信用の Ogg Opus 一時圧縮ファイル。 | 内容を Base64 化して送信 | 送信処理終了時（`finally` 節）およびアプリ起動時に削除を試行（ベストエフォート）。 |
| `Temp/conv_audio_*.wav` | **テスト環境**で MP3/M4A 等の非 PCM 外部音声を送信する際に `ffmpeg` で生成される中間 WAV。 | ファイル自体は非送信（OGG化後に内容送信） | 送信処理終了時（`finally` 節）および変換エラー時に削除を試行。利用者が選んだ外部元ファイル自体は削除しない。 |
| `config/soap_instructions.txt` | 利用者が設定した追加の記録形式・要約指示（ユーザープロンプト）。 | **送信** | 明示的な変更・削除まで永続保持。 |
| `config/dictionary.json` | 登録した専門用語辞書データ（表記・よみ・分類・有効状態）。 | 有効かつ登録ありの場合のみ整形文を送信 | 同上。 |
| `config/app_settings.json` | 音声入力デバイス、相談日時付加設定、HMAC 鍵初期化状態、接続テスト履歴、および**利用規約同意記録**（`terms_consent`：同意有無・版数・日時のみ。氏名やメールアドレス等の個人情報は非保存）。 | **非送信** | 同上。削除・破損時は安全側（未同意・既定値）として再確認を行う。 |
| `logs/app.log`（`.1`〜`.3`） | 動作ログ・監査ログ（`RotatingFileHandler`：1MB × 最大3世代、`PrivacySanitizingFilter` 適用）。指定モデル、応答モデル識別子（`actual_model`）、`temperature` 指定有無、利用規約同意・終了イベント等を記録。 | **非送信** | ローテーション保存。音声や SOAP 本文を意図的に出力しない設計だが、**エラー文言等に対するマスキングの100%完全性は保証されない**。 |

### 2.2 Windows DPAPI 保護ファイル（接続設定）
- **`config/profiles.dat` / `config/profiles.dat.bak`**（マジックヘッダ `MESA_DAT\x01`）：接続プロファイル設定（環境区分、プロバイダ、モデル識別子、リージョン、GCP プロジェクト ID、`credential_ref` 等）を Windows Data Protection API（`CryptProtectData`）で暗号化して保存します。API キーの生値は含みません。復号できるのは同一 Windows ログオンユーザーのみで、破損時は上書きせず送信を遮断します。

### 2.3 Windows 資格情報マネージャー（OS 資格情報ストア）
`%LOCALAPPDATA%` の**外側**にある OS 管理領域（「Windows 資格情報」→「汎用資格情報」、ターゲット名 `MedicalSOAPAssistant`）に保存されます。

- **Google AI Studio API キー**（アカウント：`cred_*`）：HTTPS ヘッダ経由で Google へ送信。`%LOCALAPPDATA%` フォルダを削除しても OS 側に残存するため、破棄時はアプリ内の接続設定画面または資格情報マネージャーから削除する必要があります。
- **音声出自検証 HMAC 鍵**（アカウント：`mesa_audio_vault_primary` / `backup`）：**外部非送信**。双方の鍵が消失（`KEY_LOST`）した場合は安全のため既存録音の送信および新規録音を停止し、起動時・録音開始時の明示的な承認を経て新鍵を再発行することで以後の新規録音・送信のみ再開できます（旧録音の遡及再署名は行いません）。

### 2.4 Google Cloud ADC（Vertex AI 用認証・MeSA 管理外）
Vertex AI の認証には、MeSA 独自のパスワード保存ではなく Google Cloud CLI 等が生成する **Application Default Credentials（ADC）** を使用します（`GOOGLE_APPLICATION_CREDENTIALS`、`CLOUDSDK_CONFIG`、または `%APPDATA%\gcloud\application_default_credentials.json`）。

- MeSA は**対話ログイン由来の `authorized_user` 形式のみ**を受け入れ、サービスアカウント秘密鍵 JSON の利用は拒否します（Fail-Closed）。
- Google Workspace / Cloud Identity 等の組織ポリシーが適用される環境では、セッション有効期限（既定 16 時間等）によるトークン失効が発生し得ます。送信時に ADC の失効・未認証を検知した場合、MeSA は接続設定の再確認を促すエラーを表示し、本番環境・テスト環境双方の Vertex AI 接続確認状態を未確認へ戻します。

---

## 3. 録音から送信・削除までのデータフロー

```mermaid
flowchart TD
    S1["1. 録音・ローカル保存\n16kHz モノラル PCM → records/*.wav + HMAC署名"] --> S2["2. 送信前検証\n鍵検証・HMAC出自検証・サイズ上限確認"]
    S2 --> S3["3. 一時圧縮\nOgg Opus → Temp/temp_opus_*.ogg\n(テスト外部非PCMのみ Temp/conv_audio_*.wav 経由)"]
    S3 -->|"HTTPS (TLS 443)\nインライン Base64 音声"| S4["4. Google AI 送信\nmodels.generate_content"]
    S4 --> S5["5. 応答・モデル検証\nfinish_reason == STOP / text / model_version照合"]
    S5 --> S6["6. SOAP 画面表示\nメモリ上のみ保持（DB・ファイル保存なし）"]
    S6 -->|"通常送信・表示成功"| S7["7. 元 WAV 削除試行\nrecords/*.wav・.meta 削除\n（※失敗時・保持モード時は残存）"]
    S4 -.->|"finally 節"| S8["一時ファイル削除試行\nTemp/*.ogg・conv_audio_*.wav"]
```

> [!NOTE]
> **データ送信に関する重要な技術的事実**
> 1. **音声データ自体は Google へ送信されます**：元の非圧縮 WAV ファイルは送信されませんが、その音声内容は Ogg Opus に圧縮のうえ Base64 テキスト化され、JSON リクエスト本文として Google へ送信されます（Base64 は形式変換であり、暗号化は通信路の TLS/HTTPS が担います）。
> 2. **Google Files API は不使用です**：事前アップロード型のクラウドファイル保存は使いません。ただし「Files API を使わないこと」は「Google 側にデータが一切保持されないこと」を意味しません。

---

## 4. Google へ送信される情報・送信されない情報

### 4.1 送信される情報（`audio_processor.py` / `ai_client.py` 確認済み仕様）
- **音声データ**：`audio/ogg`（Ogg Opus バイナリのインライン送信）。
- **システムプロンプト**：Open Beta 採用版（`Candidate_06` 凍結文字列）を `system_instruction` として固定設定。音声にない情報の推測補完抑制、聞き取りが不明瞭な箇所への要確認注記、患者等と医師判断の区別、プロンプトインジェクション抑止等を指示。
- **ユーザー指示プロンプト**：`config/soap_instructions.txt` の内容。
- **専門用語辞書情報（条件付き）**：辞書機能が有効かつ登録語が存在する場合のみ、`{canonical} (よみ: ... / 分類: ...)` 形式の整形テキストをユーザー指示末尾に結合して送信（`dictionary.json` ファイル丸ごとは送信しません）。
- **生成制御パラメータ・モデル指定**：
  - `response_mime_type="text/plain"`、接続プロファイルのモデル識別子。
  - `temperature`：同梱カタログ `model_catalog.json` に基づき、3.5 世代以前の掲載モデルでは `0.0` を指定、3.6 世代以降・カタログ未掲載モデル・カタログ破損時の承諾後送信では非指定（`None`）とします。
  - **応答モデルの確認**：応答に含まれる `response.model_version` を確認し、指定モデルと異なる場合は接続設定を自動上書きせず警告表示・ヘッダ色で通知します（取得できない場合は未確認扱い）。
- **認証資格情報**：Google AI Studio 利用時は API キー（HTTP ヘッダ）、Vertex AI 利用時は ADC 由来の OAuth トークン。

### 4.2 明示的に送信されない情報（ローカル完結）
- 非圧縮 WAV ファイル本体、音声ファイル名・ローカルパス、相談日時（受信後にローカルで画面先頭へ付加）、`profiles.dat`、`app_settings.json`、`logs/app.log`、HMAC メタデータ、`APP_VERSION`（ただし、Python SDK / `httpx` の通信層が生成する標準 User-Agent や TCP/IP 接続情報は除きます）。

---

## 5. Google 側のデータ取扱い・保持・地域条件（2026年12月10日確認時点）

現行 MeSA（`requirements.txt`：`google-genai==2.31.0`）は、AI Studio・Vertex AI のいずれに対しても開発者向けログ保存を制御する `store` パラメータを送信していません（`store=False` を必須の安全対策とは位置づけていません）。`store` 引数を渡さないことは Google 側での保持が一切ないことを意味せず、以下の Google 公式仕様が適用されます。

### 5.1 Google AI Studio / Gemini Developer API（テスト環境専用）
| 区分 | モデル学習・製品改善 | 人手レビュー | データ保持・ログ保存（`2026-12-10` 確認） | 処理地域・禁止事項 |
|---|---|---|---|---|
| **無料枠（`Unpaid Services`）**<br>※`Contributor Tier` 含む | **利用される** | アカウント等を切り離したうえで**人手閲覧・注記の対象** | 無料枠は製品改善用データ処理の対象（開発者向け Project Logs 保管機能は非対象）。 | 処理国非固定。**個人情報・機微情報・機密情報の送信は規約で禁止**。 |
| **有料枠（`Paid Services`）**<br>※API キー所属 GCP に有効な Cloud Billing 紐付け時 | **利用されない**（DPA 適用） | 通常レビューなし。**ただし Abuse Monitoring で疑義検知時は認定担当者が確認し得る** | **① 不正利用監視（Abuse Monitoring）**：`Prompts` / `Contextual Information` / `Output` を **55日間** 保持（※送信した Ogg 音声バイナリ自体が同じ 55日保持・直接聴取の対象となるかは公開資料から未確認）。<br>**② 開発者向け Logs & Datasets**：`2026-10-26` 以降作成の Paid プロジェクトは `generateContent` 既定値が **`store=true`（55日保持、Dataset 保存時は期限なし／共有時は無料枠条件）**。AI Studio の Settings で無効化可能だが、**Settings 無効化後も Abuse Monitoring や一時キャッシュは停止しない**。 | Google 設備所在国で一時処理・キャッシュされ得る（日本国内限定保証なし）。臨床診療・医療助言等は規約の `Use Restrictions` で制限。 |

### 5.2 Google Cloud Vertex AI（本番環境・テスト環境）
| 項目 | 確認済み公式仕様（`2026-12-10` 確認） | 留意事項・未確認境界 |
|---|---|---|
| **モデル学習** | 顧客の事前許可または指示なく顧客データを AI/ML モデルの学習に使用しない（Service Specific Terms / CDPA）。 | 学習非利用であっても、下記の安全監視ログ・暗黙キャッシュにより完全なゼロ保持は自動成立しない。 |
| **安全監視・一時ログ（Abuse Monitoring）** | 違反検知時に確認目的でプロンプト・応答を一時保存し得ます（公開資料系統により選択リージョン内で最大 30日または 90日の記載、かつ海外含む Google 担当者による人手確認対象となり得ます）。 | **一般のオンライン契約（クレカ払い）では原則有効であり、人手確認・国外アクセス対象となるリスクを排除できません。** 必ずしも厳密な ZDR 自体が唯一の法的要件となるわけではありませんが、Google 側では人手確認をなくす手段が法人契約・正規代理店経由の個別 Abuse Monitoring オプトアウト（ZDR 適用）契約となるため、取得済み組織を除き Open Beta 現版は非臨床専用としています。インライン音声バイナリの保持範囲細部は未確認。 |
| **暗黙的キャッシュ（Implicit Cache）** | 応答高速化のためプロジェクト分離された一時キャッシュ（最大 24 時間で自動削除、学習非利用）が既定で動作し得る。 | ZDR 要件を厳格に求める場合は利用者側プロジェクト／組織でのキャッシュ無効化設定（`disableCache` 等）が必要。 |
| **リージョンと国内処理** | **`asia-northeast1`（東京）**：Gemini 標準リージョンおよび Data Residency（保管・ML 処理）対応として明記。<br>**`asia-northeast2`（大阪）**：本番環境で選択可だが、モデル・世代により標準提供外でエラーとなる場合がある。<br>**`global`**（テスト環境のみ選択可）：高可用性ルーティングのため**日本国内処理・Data Residency 非保証**。 | 実際の可用モデルおよび東京・大阪間での提供状況は Google 側の展開状況に依存。 |
| **医療・臨床制限の留保** | Google Cloud Service Specific Terms `20(e) Healthcare Restrictions` は臨床目的・専門的医療助言代替等を制限（非臨床研究・スケジュール・事務処理等は制限外と補足）。 | 医師が診察録音から作成する下書き補助が同条項とどう整理されるかについて、Google の個別解釈・包括承認は未取得（残余リスクとして利用規約第4条・第6条で明示）。 |

---

## 6. ローカル保護・メモリ揮発・削除仕様と限界

1. **HMAC 出自検証と OS 保護の役割分担**：`records/*.wav` 末尾の `MESA v2` チャンクは「自端末・自ユーザーが録音した音声と差し替えられていないか」を検証する仕組みであり、音声ファイルを暗号化して他者から読めなくするものではありません。端末紛失や共有 PC での覗き見防止には、Windows アカウント分離・強固なログイン認証・BitLocker 等の OS 暗号化が不可欠です。
2. **元録音 WAV の削除タイミングと医師の確認手順**：通常送信では、API から正常応答（`finish_reason == STOP` かつ空でないテキスト）を受け取り、メイン画面へ SOAP を挿入した直後に `records/*.wav` および `.meta` の削除を試行します。挿入失敗・通信エラー・送信キャンセル・外部他アプリによるファイルロック時は削除せず端末に保持します。**削除後はアプリから元音声を聞き直せないため、医師は診察時の認識・記憶・手元メモ等と照合して確認・修正してください**。
3. **Windows における削除の物理的限界**：MeSA が行う削除は Windows/NTFS の標準的な論理削除（`os.remove`）であり、ストレージ領域への零埋め物理消去は行いません。
4. **一時ファイルとメモリの揮発性**：`Temp/*.ogg` / `Temp/conv_audio_*.wav` は送信完了時および起動時に削除を試行します。生成された SOAP 下書きは GUI テキスト欄（メモリ）上にのみ存在し、アプリからデータベースやファイルへ自動保存しません。ただし、OS のページファイル、クリップボード履歴、画面キャプチャ等の OS 側機能は MeSA の管理対象外です。

---

## 7. 責任分界モデルおよび誤送信・障害時の対応

| 区分 | 主な担当範囲と責任 |
|---|---|
| **利用者（医師・医療機関）** | テスト環境への実患者音声・PII 非投入／本番環境での国内リージョン・組織規定・医療法規遵守／生成された SOAP 下書きと記憶・メモとの照合確定／AI Studio（課金・Logs 設定）および GCP・ADC 認証・セッション管理／端末の OS・暗号化・物理セキュリティ管理。 |
| **MeSA 開発者** | ローカル完結アーキテクチャ・送信最小化・DPAPI/Vault/HMAC/Fail-Closed の実装維持／ソースコード上確認できる挙動および公開一次資料に基づく既知リスク・未確認事項の誠実な開示。 |
| **Google** | Gemini API / Vertex AI のインフラ運用、通信・保管暗号化、モデル更新・ルーティング、Abuse Monitoring・キャッシュ・Data Residency の規約通りの提供。 |

### 誤入力・誤送信・鍵漏洩時の緊急対応（非 PHI 原則）
1. **即時停止**：録音・送信作業を直ちに中止し、送信前であればアプリを終了またはファイルを安全に退避・削除してください。
2. **認証情報の即時無効化**：キーや認証情報の漏洩疑いがある場合は、Google AI Studio で対象 API キーを削除・無効化するか、Vertex AI 環境で `gcloud auth application-default revoke` を実行してください。
3. **Google 側データの回収不能性**：MeSA には送信済み API リクエストを取り消す機能がなく、開発者も Google 側の保持データを閲覧・回収・削除できません。端末側 WAV の削除によっても Google 側のデータは削除されません。
4. **不具合・インシデント連絡時の絶対禁止事項**：開発者への連絡や Issue 報告等に、**患者情報、実音声、SOAP 本文、生ログ全文、スクリーンショット（内容が映るもの）、API キー、GCP 認証情報を絶対に添付・記載しないでください**。

---

## 8. 参考公式資料（2026年12月10日確認基準）および改訂履歴

### 主な参考一次資料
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
| **第18版** | **2026-12-12** | **Open Beta 適用版**：Closed Beta 固有手順（Gate A-2・First Wave 等）を削除し、利用規約第15版と役割分離。テスト環境／本番環境（日本語表記統一）、Vertex AI / ADC（`authorized_user`・再認証回復）、`app_settings.json` の `terms_consent`、応答 `model_version` 照合・`model_catalog.json` による `temperature` 制御、および 2026-12-10 再確認の Google 公式資料（AI Studio Logs `store=true` 既定と `google-genai==2.31.0` 維持、Vertex AI 安全ログ・24hキャッシュ・東京/大阪/`global` 差・`SST 20(e)` 留保）を反映。 |
| **第19版** | **2026-12-15** | **不正利用監視（Abuse Monitoring）リスク再評価・運用区分見直し**：Vertex AI 標準オンライン契約では Abuse Monitoring により一時保管・海外含む人手確認対象となり得る点（本質的懸念は人手監視・越境アクセスであり、Google 側では個別オプトアウト〔ZDR〕契約でのみ回避可能である点）を明確化し、利用規約第16版と整合させて Open Beta 現版の本番環境も原則「非臨床検証専用」へ改訂（法人・正規代理店経由での個別オプトアウト契約取得時のみ例外余地を明記）。 |
