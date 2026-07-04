# 画像・動画ファイルダウンローダー兼HTMLリンク抽出ツール

CSVで指定したURL群を巡回し、画像・動画ファイルはローカルへ保存、HTMLページは
リンクを抽出して次段の入力用CSVとしてstdoutへ出力する、シングルファイルのPython製
CLIツールです。

## 目的と特徴

- **1つのツールで2つの役割を担う**: 画像・動画は保存、HTMLはリンク抽出という
  分岐処理を1回のHTTPアクセスで完結させます。stdout出力をそのまま次回実行の
  入力CSVとして再利用すれば、ページを辿って画像・動画を収集していく
  クローラー的な使い方ができます。
- **ドメインに優しい設計**: ドメインごとに最終アクセス時刻を管理し、
  同一ドメインへは1秒以上の間隔を空けてアクセスします。リトライも
  429（レート超過）や5xx系のみに限定し、`Retry-After`ヘッダーを尊重します。
- **安全な保存先パス**: URLのパスをそのままファイルシステムパスへ変換する際、
  `..`等によるパストラバーサルを防止し、必ず`downloads/`配下に収まるように
  検証します。
- **downloaded.csvによる重複ダウンロード防止**: プログラム実行中、最初に
  カレントディレクトリの`downloaded.csv`を開いた時に1度だけ実行日時を記録し、
  3列目に同一URLが既に記録されていればダウンロードをスキップします。
  新規にダウンロードした場合は`<title>,<リンク元url>,<リンク先url>`を
  追記します。
- **堅牢な例外処理**: 1行（1URL）の失敗が全体のバッチ処理を止めません。
  ダウンロード中の書き込みも一時ファイル経由のアトミックな置き換えとし、
  失敗時に中途半端なファイルが残らないようにしています。
- **テスト済み**: pytestによる単体・結合テスト（45ケース）を備えています。

## 必要なディレクトリ構造

```
.
├── downloader.py         # 本体スクリプト
├── input.csv             # 入力CSV（任意のファイル名。-iオプションで指定）
├── downloaded.csv        # 実行時に自動生成される、ダウンロード済みURLの記録
└── downloads/             # 実行時に自動生成される保存先ディレクトリ
    └── example_com/       # ドメイン名の "." を "_" に変換したディレクトリ
        └── a/b/c/
            └── d.jpg
```

画像・動画URL `https://example.com/a/b/c/d.jpg` は `downloads/example_com/a/b/c/d.jpg`
に保存されます。パスが末尾スラッシュの場合やドメインのみの場合は `index`
というファイル名にフォールバックします。

## 依存ライブラリの導入手順

Python 3.9以上を想定しています。

```bash
pip install requests beautifulsoup4
```

テストを実行する場合は追加で以下も導入してください。

```bash
pip install pytest
```

（`urllib3`は`requests`の依存として自動的に導入されます）

## 実行例

### 基本的な実行

入力CSVは `<title>,<リンク元url>,<リンク先url>` の3列で、実際に処理されるのは
3列目（リンク先url）のみです。1・2列目は未使用でも構いません。

```csv
サンプルページ,https://ref.example.com/from,https://example.com/page.html
,,https://example.com/a/b/c/d.jpg
,,https://example.com/movie/e.mp4
```

```bash
python downloader.py -i input.csv
```

HTMLページを処理した場合、抽出したリンクの数だけ
`<title>,<リンク元url>,<リンク先url>` 形式のCSV行が標準出力(stdout)へ出力されます。
画像・動画URLの場合は`downloads/`以下へ保存され、標準出力には何も出力されません。

### downloaded.csv による重複ダウンロード防止

カレントディレクトリの`downloaded.csv`（無ければ自動作成）へ、以下の2種類の
行が追記されます。

```csv
[20260704:145511]
サンプルページ,https://ref.example.com/from,https://example.com/a/b/c/d.jpg
```

- `[YYYYMMDD:HHMMSS]` 形式の1列のみの行: プログラム実行中、最初に
  `downloaded.csv`を開いた時に1度だけ、実行日時を記録するセッション区切り
  として追記されます（画像・動画をダウンロードするたびには追記されません）。
- `<title>,<リンク元url>,<リンク先url>` 形式の3列の行: 実際にダウンロードを
  行った際に追記されます。

次回以降の実行で3列目（リンク先url）に同一URLが既に記録されている場合、
ファイルが存在していてもいなくてもダウンロードそのものをスキップします
（`downloads/`配下のファイル有無によるスキップとは別に判定されます）。

### 出力をファイルへ保存し、次段の入力として再利用する

```bash
python downloader.py -i input.csv > output.csv 2> error.log

# outputをさらに入力として渡し、リンク先を辿ってダウンロードを続ける
python downloader.py -i output.csv > output2.csv 2>> error.log
```

### コマンドラインオプション

```bash
python downloader.py -i <入力CSVファイルパス>
python downloader.py --input <入力CSVファイルパス>
```

| オプション | 必須 | 説明 |
|---|---|---|
| `-i`, `--input` | ○ | 入力CSVファイルのパス |

## 想定されるログ出力例

ログはすべて標準エラー出力(stderr)へ出力され、標準出力(stdout)はCSVの
出力専用として扱われます。

以下は実際にローカルサーバーへ向けて実行した際の出力例です。

```
2026-07-02 17:32:03,151 [INFO] 保存完了: downloads\127_0_0_1_8123\a\b\c\d.jpg
2026-07-02 17:32:13,055 [INFO] スキップ（既存ファイル）: downloads\127_0_0_1_8123\a\b\c\d.jpg
2026-07-02 17:32:24,273 [WARNING] 非対応タイプ: application/pdf (http://127.0.0.1:8123/doc.pdf)
2026-07-02 17:32:25,279 [ERROR] アクセス失敗: http://127.0.0.1:8123/missing.html (404 Client Error: File not found for url: http://127.0.0.1:8123/missing.html)
2026-07-02 17:32:25,280 [WARNING] 不正な行をスキップ(3行目、列数=2): ['bad_row', 'http://only-two-cols.example.com']
2026-07-02 17:32:34,775 [CRITICAL] 入力ファイルが見つかりません: does_not_exist.csv
```

（保存先パスの区切り文字はOSに依存します。上記はWindows環境での実行例です）

## 処理フローの概要

```mermaid
flowchart TD
    A["CSV入力 (-iで指定)"] --> A1["DownloadedLog.mark_session()
downloaded.csvを開き、実行日時を1度だけ追記"]
    A1 --> B["read_input_csv()
1行ずつ (title, リンク元url, リンク先url) を読み込む"]
    B -- "列数が3列でない行" --> B_SKIP["WARNINGログを出しスキップ"]
    B --> C["process_row()
3列目のURLに対して以下を実行"]
    C --> D["RateLimiter
同一ドメインへの連続アクセスを1秒以上空ける"]
    D --> E["HttpClient.get()
タイムアウト・限定リトライ付きでHTTPアクセス"]
    E -- "タイムアウト/接続エラー/HTTPエラー" --> E_ERR["ERRORログを出し当該行のみスキップ"]
    E --> F{"Content-Typeによる分岐"}

    F -- "image/* または video/*" --> G["handle_media()"]
    G --> G1{"downloaded.csvの3列目に同一URLあり？"}
    G1 -- "あり" --> G_SKIP1["ダウンロードをスキップ"]
    G1 -- "なし" --> G2["DownloadPathBuilder
URLから保存先パスを構築"]
    G2 -- "既存ファイルあり" --> G_SKIP2["ダウンロードをスキップ"]
    G2 -- "既存ファイルなし" --> G3["downloads/&lt;domain&gt;/&lt;path...&gt;
へ一時ファイル経由で保存"]
    G3 --> G4["downloaded.csvへ
&lt;title&gt;,&lt;リンク元url&gt;,&lt;リンク先url&gt; を追記"]

    F -- "text/html" --> H["handle_html()"]
    H --> H1["extract_title()
&lt;title&gt;を取得しファイル名向けに変換"]
    H1 --> H2["extract_links()
href/srcを絶対URLへ変換・重複除去"]
    H2 --> H3["抽出したリンクの数だけ
&lt;title&gt;,&lt;リンク元url(=今回取得したURL)&gt;,&lt;リンク先url&gt;
をCSV形式でstdoutへ出力"]

    F -- "その他のContent-Type" --> I["handle_unsupported()
「非対応タイプ」としてWARNINGログをstderrへ出力するのみ"]
```



## 制約・既知の注意点

- レートリミットはプロセス内・シングルスレッド前提です。複数プロセスを
  同時起動した場合はドメインごとの間隔は保証されません。
- `downloaded.csv`への読み書きにも排他制御はありません。複数プロセスを
  同時起動した場合、同一URLが重複して記録・ダウンロードされる可能性があります。
- HTML本体そのものは保存対象外です（リンク抽出のみを行います）。
- Windowsでファイル名に使用できない予約デバイス名（`CON`, `NUL`等）を
  考慮したファイル名変換は行っていません。該当した場合はOSErrorとして
  ログに記録され当該行はスキップされます。

## ライセンス

本プロジェクトは **Apache License 2.0** の下で提供されています。

詳細については、リポジトリ内の [LICENSE](./LICENSE) ファイルをご覧ください。
