# MeSA (Medical SOAP Assistant)

- **対象バージョン**: MeSA `v2.5.0-beta.1`（Open Beta 版 / Windows 64-bit デスクトップアプリケーション）
- **ライセンス**: MIT License（[`LICENSE.txt`](LICENSE.txt)）
- **最終更新日**: 2026年12月29日

> [!IMPORTANT]
> **ご利用前に必ずご確認ください**
> 1. **診療記録下書きの事務補助ツールです**：本ソフトウェアは、診察会話等の音声をもとに生成 AI を用いて SOAP 形式の下書きを作成する補助ツールです。診断・治療方針・処方の決定や医学的判断の代替には使用できません。また、薬機法上のプログラム医療機器（SaMD）としての承認・公的な非該当判断は取得していません。
> 2. **3 つの接続経路の使い分け（国内 ZDR 対応）**：
>    - **本番環境（国内限定）**：個人クリニックや単独導入でも初日から国内 ZDR 構成で利用できる **AmiVoice (nolog) + Amazon Bedrock（東京 `ap-northeast-1` / `jp.*` / AWS「データ保持なし」設定前提）** と、法人・正規代理店経由で個別に Abuse Monitoring オプトアウト（ZDR）契約を結べる組織向けの **Google Cloud Vertex AI（東京・大阪限定／音声一体型・推奨）** に対応しています（※オプトアウト契約のない標準 Vertex AI オンライン契約には実患者データを送信しないでください）。
>    - **テスト環境**：無料で手軽に試せる **Google AI Studio**（テスト環境限定）のほか、Vertex AI・AmiVoice + Bedrock を利用できます。テスト環境は **100% 架空の会話・模擬音声専用** です。
> 3. **送信後の音声の扱い（一時保持・聞き直し対応／即時削除）**：既定では送信後もアプリ起動中のみ暗号化音声（`.mesaenc`）を一時保持し、AmiVoice＋Bedrock 経路ではタイムスタンプから該当箇所を聞き直せます（通常終了時に `.mesaenc` と復号鍵を自動削除し、端末に極力残さない設計です。「⚙ その他設定」で画面表示直後に即時削除するモードへ切替可能）。**いずれの場合も必ず医師ご自身の診察時の認識・記憶・手元メモ等と照合して内容を確認・修正してください**（終了後も検証用に音声を残したい場合はテスト環境の「`⚡ 音声を残して送信 (SOAP検証用)`」を使用します）。
> 4. **起動時同意・設定ファイル版数**：初回起動時および規約改定時には、[`docs/USER_TERMS_AND_DISCLAIMER.md`](docs/USER_TERMS_AND_DISCLAIMER.md)（第18版）への同意が必要です。また `v2.2.0-beta.1` では接続設定 `profiles.dat` を **v2 形式** へ拡張しています（旧版 `v1` からの読込は自動対応、保存後の `v2` ファイルは旧版 `v2.1.1-beta.1` 以前から原本保護されます）。

---

## 1. MeSA の特徴と基本的な流れ

MeSA は開発者管理の中継サーバー・クラウドストレージ・患者データベースを持たず、利用者の Windows PC から利用者自身の接続設定を通じて契約先の外部 AI（AmiVoice + Amazon Bedrock、または Google AI）へ直接通信するローカルクライアントです。リアルタイムストリーミングは行わず、**「ローカルで暗号化録音 → 送信操作時にメモリ上で圧縮して直接送信」** の方式を採用しています。

```mermaid
flowchart LR
    Rec["1. ローカル暗号化録音\n(PC内に.mesaenc保存 / 通信なし)"] --> Select["2. 音声確認・送信\n(一覧から選択 / オンメモリOpus圧縮)"]
    Select --> Send["3. 外部 AI へ直接送信\n(HTTPS TLS 443 直接送信)"]
    Send --> Review["4. 医師による確認・修正\n(記憶・メモと照合 / 手動転記)"]
```

### 主な機能
- **ローカル暗号化録音（16kHz モノラル 16-bit PCM → `.mesaenc`）**：録音中から約 3 秒チャンクごとに AES-256-GCM でオンザフライ暗号化して保存し（録音ごとの復号鍵は Windows 資格情報マネージャーへ分離保管）、平文 `.wav` をディスクへ書き出しません。入力音量レベルの確認（連続 5 秒無音・ミュート警告およびクリッピング警告付き）、オンメモリ確認再生（停止時 0 埋め解放）に対応し、録音中に外部通信は発生しません。
- **完全オンメモリ Ogg Opus 圧縮（32 kbps / VOIP）と直接送信**：送信時にメモリ上で直接 `audio/ogg` へ圧縮し、一時 `.ogg` ファイルをディスクへ書き出さずに選択した接続先（AmiVoice + Amazon Bedrock、または Google AI）へ直接 HTTPS 送信します（Google Files API / GCS / S3 等の事前保存 API は不使用）。テスト環境の外部音声変換（FFmpeg）および 5 秒マイクテストも完全オンメモリ化しています。
- **SOAP 下書き表示・タイムスタンプ聞き直し・快適な編集とコピー**：生成結果はアプリ起動中のメモリ（RAM）上のみで保持され（ディスク非保存）、`不明瞭` / `要確認` / `聞き取り困難` の記述を自動ハイライトし件数を表示します。AmiVoice＋Amazon Bedrock 経路（一時保持時）では左端にクリック可能なタイムスタンプ（ノート風縦罫線付き）を表示し、該当箇所の 1.5 秒手前から聞き直せます。日本語 IME ON の状態でも `Ctrl+C / X / V / A / Z / Y` および右クリックメニューが動作し、コピー時はタイムスタンプを自動除去してカルテへ綺麗に貼り付けられます（自動保存や電子カルテとの自動連携は行いません）。
- **システム指示（`Candidate_06`）とユーザーカスタマイズ**：音声にない情報の推測補完や患者要望と医師判断の混同を抑え、聞き取れたが一部不明瞭な箇所に `（不明瞭部分あり要確認）` を付記する固定のシステム指示を組み込んだうえで、出力形式指示（`soap_instructions.txt`）および専門用語辞書（`dictionary.json`）を調整できます（※完全な誤り防止や決定性は保証されません）。
- **miniGUI・グローバルショートカット・設定バックアップ・ダークモード（`v2.3.0`〜`v2.4.0-beta.1`）**：電子カルテや訪問診療の邪魔にならない小型ウィンドウ（**縦長コンパクト／横長バー** の 2 レイアウト・保存件数・経過時間・音量バー・最前面固定・録音終了時の自動復帰なし）、専用スレッド化された Windows 標準 `RegisterHotKey` によるグローバルショートカット（`Ctrl+Alt+R` 録音トグル／`Ctrl+Alt+M` miniGUI 切替）、「⚙ その他設定」からの **外観テーマ切替（システム連動／ライト／ダーク）**・API キー除外設定エクスポート／インポート・ログフォルダ／ライセンス通知参照に対応しています。また送信中・録音中・再生中の無効ボタン統一グレーアウト表示および強制終了復旧音声の安全検証後確定署名送信にも対応しました。

### 外部 AI への通信が発生する操作
MeSA から外部 AI へ通信を行うのは、次の **2 操作のみ** です（録音・試聴・辞書編集等では外部通信を行いません）。

| 操作 | 主な送信内容 | 目的 |
|---|---|---|
| **「AI接続設定」内の「接続テスト」** | 最小限の疎通確認文字列 | API キー／ADC 認証およびリージョン・モデルの疎通確認 |
| **メイン画面の送信ボタン操作** | 選択音声（Ogg Opus）＋指示文＋有効時辞書用語＋生成設定 | SOAP 下書きの生成 |

---

## 2. 動作モードの区分（テスト環境／本番環境）

| 区分 | 利用可能な接続先・認証方式 | リージョン制約 | 入力できる音声・データ | 主な用途 |
|---|---|---|---|---|
| **テスト環境** | Google AI Studio（API キー・無料枠あり）<br>Vertex AI（ADC 認証）<br>AmiVoice (nolog) + Amazon Bedrock（2鍵 API キー） | AI Studio：指定不可（処理国非固定）<br>Vertex AI：`global` 等も選択可<br>AmiVoice + Bedrock：東京 `ap-northeast-1` / `jp.*` 固定 | **100% 架空の会話・模擬音声・合成音声のみ**<br>（※実患者情報・要配慮個人情報・無承諾の第三者肉声は禁止） | 導入テスト、プロンプトや辞書設定の検証（音声保持・外部音声ファイル送信機能あり） |
| **本番環境**<br>（国内限定） | **① AmiVoice (nolog) + Amazon Bedrock**（2鍵 API キー）<br>**② Vertex AI**（ADC 認証） | **① 東京（`ap-northeast-1`）かつ国内推論プロファイル（`jp.*`）固定**<br>**② 国内リージョン（東京 `asia-northeast1` ／ 大阪 `asia-northeast2`）限定** | **①**：AWS「データ保持なし（ZDR）」設定済み前提での国内 ZDR 検証・事務補助利用<br>**②**：法人／正規代理店経由で個別に Abuse Monitoring オプトアウト（ZDR）契約を結べる組織向け（※標準契約では模擬音声検証専用） | 診療記録下書き作成の事務補助（通常送信のみ。既定は一時保持・通常終了時に自動削除、設定で表示直後の即時削除へ切替可） |

> [!NOTE]
> **Google AI Studio / Vertex AI 側の規約・不正利用監視（Abuse Monitoring）・ZDR について**
> - AI Studio **無料枠（`Unpaid Services`）** は Google 側の製品改善（学習）および人手レビューの対象となり、個人情報等の送信が規約で禁止されています。
> - Vertex AI を含む **標準のオンライン契約（クレジットカード払い）** では、モデル学習に利用されない一方、不正利用監視ログ（Abuse Monitoring：一時保管および海外拠点含む人手確認可能性）が原則有効となります。必ずしも全方式で厳密な完全非保持（ZDR）自体が唯一の要件となるわけではありませんが、Google 側では人手確認リスクを確実に断つ手段が法人・正規代理店経由の個別オプトアウト（ZDR）契約となるため、一般契約では Open Beta 現版の実臨床利用を不可としています。詳細は [`docs/DATA_PRIVACY_AND_SECURITY_POLICY.md`](docs/DATA_PRIVACY_AND_SECURITY_POLICY.md) 第5節をご確認ください。

---

## 3. モデル制御・認証保護・ローカルデータ管理

### モデル選択と実処理モデルの確認
- **モデル指定**：AI 接続設定の「モデル」欄は候補からの選択と手書き入力の両方に対応しています（新規作成時の初期設定識別子は `gemini-3.8-flash` ですが、左ペインの疎通確認メモを参考に、接続先と時期に応じて有効なモデルを指定できます）。
- **`temperature` の世代別制御**：同梱の [`model_catalog.json`](model_catalog.json) に基づき、3.5 世代以前の掲載モデルでは `temperature=0.0` を送信し、3.6 世代以降・未掲載モデル・カタログ破損時の承諾後送信では `temperature` を指定せず送信します。
- **別モデルへの自動転送時の通知**：Google 側で指定モデルと異なるモデル（`response.model_version`）で処理された場合、設定値を勝手に上書きせず、ダイアログおよび上部ステータス表示（紫色「`別モデル動作中`」）で通知します（取得できない場合は「実処理モデル未確認」として扱います）。

### 認証保護とローカル保存の 4 領域
- **1. `%LOCALAPPDATA%\MedicalSOAPAssistant\`（暗号化録音・設定・ログ領域）**：`records/*.mesaenc`（オンザフライ AES-256-GCM 暗号化録音。既定モード A では通常終了時に、モード B では表示直後に本体と復号鍵を同期削除。旧 `.wav` は `[旧形式・未暗号化]` として互換読取）、`config/`（`soap_instructions.txt`, `dictionary.json`, `app_settings.json`〔同意版数・日時等の `terms_consent` 保存・PII 非保存〕）、`logs/app.log`（動作・監査ログ、1MB × 3世代）。※`Temp/` への一時音声ファイル書き出しは廃止（完全オンメモリ化）、SOAP 下書き・タイムスタンプもメモリ限定保持（ディスク非保存）。
- **2. Windows DPAPI 保護**：`config/profiles.dat`（接続設定。API キー生値は非保持、同一 Windows ログオンユーザーのみ復号可）。
- **3. Windows 資格情報マネージャー**：各 API キー（AmiVoice / Amazon Bedrock / Google AI Studio）、録音ファイル単位の DEK（`mesa_rec_dek:*`・ファイル削除と同期破棄／起動時孤児清掃）、および旧版 WAV 互換 HMAC 鍵を OS 資格情報ストア（`MedicalSOAPAssistant`）に保管。
- **4. Google Cloud ADC（MeSA 管理外）**：Vertex AI 利用時は `gcloud auth application-default login` による **`authorized_user` 形式のみ** を受け付け、サービスアカウント秘密鍵 JSON は拒否します。セッション期限切れや解除を検知した場合は再認証案内を表示し、安全のため接続確認状態をリセットします。

---

## 4. 同梱ドキュメント一覧

| 文書 | 内容・役割 |
|---|---|
| **`README.md`**（本書） | MeSA Open Beta の全体概要・機能・環境区分・導入入口 |
| **[`SETUP_GUIDE.txt`](SETUP_GUIDE.txt)** | 初回起動時の同意確認、AI Studio（API キー）および Vertex AI（ADC）の接続設定手順 |
| **[`docs/USER_MANUAL.md`](docs/USER_MANUAL.md)** | 画面の見方、録音・送信・SOAP 修正・コピー、プロンプト・辞書設定の操作マニュアル |
| **[`docs/USER_TERMS_AND_DISCLAIMER.md`](docs/USER_TERMS_AND_DISCLAIMER.md)** | **第18版（Open Beta 正本）**：利用条件、3 経路の位置づけ・ZDR 前提条件、送信後一時保持／即時削除・医師確認責任、SaMD 留保、免責事項 |
| **[`docs/DATA_PRIVACY_AND_SECURITY_POLICY.md`](docs/DATA_PRIVACY_AND_SECURITY_POLICY.md)** | **第22版（Open Beta 正本）**：オンザフライ暗号化（`.mesaenc`）・一時ファイルゼロ化・送信後一時保持＆終了時自動削除・RAM キャッシュ・タイムスタンプ仕様・外部 AI 側保持条件・削除限界・緊急対応 |
| **[`LICENSE.txt`](LICENSE.txt)** | MeSA 本体の MIT License 原文（`Copyright (c) 2026 MZCMYK`） |
| **[`THIRD_PARTY_NOTICES.md`](THIRD_PARTY_NOTICES.md)** | 同梱 OSS ライブラリ・ネイティブ DLL の著作権およびライセンス表示（`licenses/` フォルダ含む） |
| **[`CHANGELOG.md`](CHANGELOG.md)** | バージョンごとの変更履歴 |

> ※ 導入・API キー／Vertex AI（ADC）設定・更新履歴の図解ガイドは製品サイト（[https://mesa-jp.github.io/](https://mesa-jp.github.io/)）もあわせてご参照ください。

---

## 5. 動作環境と起動手順

### 動作環境
- **OS**：**Windows 11 (64-bit)** 推奨（最新のセキュリティ更新適用環境）
  - ※Windows 10 は Microsoft の公式サポートが 2025年10月14日に終了しており、MeSA での実機検証・動作保証はありません。
- **ハードウェア**：x86_64 CPU、メモリ 8GB 以上推奨、空き容量 1GB 以上（録音時間に応じて確保）、マイク入力デバイス。
- **ディスプレイ**：1280×720 以上（表示倍率 150% まで実機確認済み。175% 以上では一部ボタンが画面外に収まらない場合があります）。
- **ネットワーク**：利用する外部 AI サービス（AmiVoice / Amazon Bedrock / Google API）への HTTPS（ポート 443）接続。

### クイックスタート
1. **ZIP の展開**：配布パッケージを日本語やスペースを含まない任意のフォルダ（例：`C:\MeSA\`）に展開します。
2. **起動**：展開先フォルダ直下の **`MeSA.exe`** を実行します（`_internal/` 等の同一フォルダ構成を維持してください）。メイン画面左下の「利用規約・免責事項」リンクからいつでも規約を再確認できます。
   - ※コード署名を行っていないため、Windows SmartScreen やセキュリティソフトの警告が出る場合があります。**Defender や SmartScreen を無効化せず**、配布元の SHA-256 確認および組織のセキュリティ方針に従って利用可否をご判断ください。
3. **初回利用規約同意**：初回起動時に表示される利用規約・重要ポイントを確認し、同意のうえ起動します。
4. **接続・マイク設定**：[`SETUP_GUIDE.txt`](SETUP_GUIDE.txt) に従って AI 接続プロファイル（テスト環境または本番環境）とマイクを設定し、まずテスト環境の架空音声で動作を確認してください。

---

## 6. お問い合わせ・不具合連絡時のご注意

不具合報告やフィードバックをご連絡いただく際は、配布ページ・公式案内（[https://mesa-jp.github.io/](https://mesa-jp.github.io/) 等）記載の窓口・Issue ガイドをご確認ください。

> [!CAUTION]
> **非 PHI 原則（個人情報・機密情報の送信絶対禁止）**
> お問い合わせ、不具合報告、Issue 登録などの際には、**実患者の個人情報、録音音声ファイル、生成された SOAP 本文、API キー、GCP 認証情報、内容が確認できるスクリーンショット、目視確認前の生ログ（`logs/app.log`）を絶対に添付・記載しないでください。**

---

## 7. ソースからの実行・テスト・ビルド（開発者・技術者向け）

未署名の配布 EXE を使わずに Python 環境から直接起動したい場合や、ソースコードを確認してテスト・ビルドを行う場合は以下の手順を使用します。

- **推奨環境**：Windows 11 (64-bit) ＋ **Python 3.14.8 (64-bit)**（※音声処理ネイティブ DLL や Windows 資格情報マネージャー等を使用するため Windows 環境前提です）

### A. `.py` から直接起動する（実行のみ）
```powershell
py -3.14-64 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe main.py
```
- 仮想環境作成後は、同梱の起動ランチャー **`.\run_mesa.bat`** でも起動できます（`MESA_VENV` 環境変数 → `.venv` → `.venv_build` の順に安全検出し、見つからない場合はシステム Python へ無断フォールバックせず案内を出して停止します）。

### B. 単体テストの実行
```powershell
.\.venv\Scripts\python.exe tools/run_ci_tests.py
```
- CustomTkinter GUI テスト間の Tcl ハンドル干渉を回避するため、全テストモジュールを個別プロセスで順次実行します。

### C. 配布用フォルダ（`dist\MeSA\`）の EXE ビルド
```powershell
py -3.14-64 -m venv .venv_build
.\.venv_build\Scripts\python.exe -m pip install -r requirements-build.txt
.\build.bat
```
※ 実行時に必要な音声エンコード用ネイティブ DLL（`lib/libogg.dll`, `lib/opus.dll`, `lib/opusenc.dll`）はリポジトリ内に同梱されています（ライセンス詳細は [`THIRD_PARTY_NOTICES.md`](THIRD_PARTY_NOTICES.md) を参照）。
