#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
画像・動画ファイルダウンローダー兼HTMLリンク抽出ツール
--------------------------------------------------------------------

【入力】 CSV: <title>,<リンク元url>,<リンク先url>（3列目のみ使用）
【出力】 HTMLの場合、<title>,<リンク元url>,<リンク先url> をCSV形式でstdoutへ出力
【保存】 画像・動画の場合、downloads/<domain>/<path...> へ保存
【その他】ドメインごとのレートリミット（1秒）、タイムアウト・リトライ、
         User-Agent設定、stderrへのログ出力を行う。
"""

import argparse
import csv
import logging
import re
import sys
import time
from pathlib import Path
from urllib.parse import urljoin, urlparse

import requests
from bs4 import BeautifulSoup
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry


# =====================================================================
# 設定・定数
# =====================================================================

USER_AGENT = "downloader-bot/1.0 (+https://example.com/bot)"
REQUEST_TIMEOUT = 10  # 秒
MAX_RETRIES = 3
RATE_LIMIT_SECONDS = 1.0
DOWNLOAD_ROOT = "downloads"
RETRY_STATUS_FORCELIST = [429, 500, 502, 503, 504]
DOWNLOADED_LOG_PATH = "downloaded.csv"


# =====================================================================
# ユーティリティクラス
# =====================================================================

class RateLimiter:
    """ドメインごとの最終アクセス時刻を管理し、指定間隔を保証するクラス。"""

    def __init__(self, interval=1.0):
        self._interval = interval
        self._last_access = {}

    def wait_if_needed(self, domain):
        """
        直前アクセスから interval 秒未満しか経過していない場合、
        不足分だけ sleep してからアクセス時刻を更新する。
        """
        now = time.monotonic()
        last = self._last_access.get(domain)
        if last is not None:
            elapsed = now - last
            if elapsed < self._interval:
                time.sleep(self._interval - elapsed)
        self._last_access[domain] = time.monotonic()


class HttpClient:
    """requests.Session をラップし、タイムアウト・リトライ・User-Agentを
    一元管理するクラス。リトライは429/5xx系のみを対象とし、404等の
    恒久的なクライアントエラーはリトライしない。429時はRetry-Afterヘッダーを
    尊重する。"""

    def __init__(self, user_agent=USER_AGENT, timeout=REQUEST_TIMEOUT,
                 retries=MAX_RETRIES):
        self._timeout = timeout
        self.session = requests.Session()
        self.session.headers.update({"User-Agent": user_agent})

        retry = Retry(
            total=retries,
            backoff_factor=1.0,
            status_forcelist=RETRY_STATUS_FORCELIST,
            respect_retry_after_header=True,
            allowed_methods=frozenset(["GET"]),
        )
        adapter = HTTPAdapter(max_retries=retry)
        self.session.mount("http://", adapter)
        self.session.mount("https://", adapter)

    def get(self, url):
        """タイムアウト付きでGETリクエストを送信し、Responseを返す。"""
        return self.session.get(url, timeout=self._timeout)


class DownloadPathBuilder:
    """URLから画像・動画の保存先 pathlib.Path を構築するクラス。
    クエリ・フラグメントは無視し、"..".等のパストラバーサル要素は除去する。"""

    def __init__(self, root=DOWNLOAD_ROOT):
        self._root = Path(root)

    def build(self, url):
        """
        保存先パスを組み立てる。
        - ドメインの "." と ":" は "_" に変換する（ポート番号付きURL対応）
        - パスが空、または末尾がスラッシュの場合は "index" を補う
        - "..", "." などの危険なセグメントは除去する
        - 最終的な絶対パスが root 配下に収まらない場合は例外を送出する
        """
        parsed = urlparse(url)
        domain = parsed.netloc.replace(".", "_").replace(":", "_")
        raw_path = parsed.path

        segments = [
            s for s in raw_path.split("/") if s not in ("", ".", "..")
        ]
        if raw_path == "" or raw_path.endswith("/"):
            segments.append("index")
        elif not segments:
            segments = ["index"]

        dest = self._root / domain / Path(*segments)

        try:
            dest.resolve().relative_to(self._root.resolve())
        except ValueError:
            raise ValueError(
                f"保存先がdownloads配下から逸脱しています: {url}"
            )

        return dest


class DownloadedLog:
    """カレントディレクトリの downloaded.csv を管理するクラス。
    セッション区切りの日時記録と、URL単位でのダウンロード済み判定・記録を行う。
    ファイルには3列のCSV行（title, リンク元url, リンク先url）と
    [YYYYMMDD:HHMMSS] 形式の1列のみの日時行が混在する。"""

    def __init__(self, path=DOWNLOADED_LOG_PATH):
        self._path = Path(path)

    def mark_session(self):
        """downloaded.csvを開き（無ければ作成し）、末尾に現在日時を
        [YYYYMMDD:HHMMSS] 形式で1行追記する。プログラム実行中に
        最初にdownloaded.csvを開いた際（main()内）に1度だけ呼び出す。"""
        if not self._path.exists():
            self._path.touch()
        timestamp = time.strftime("[%Y%m%d:%H%M%S]")
        with open(self._path, "a", newline="", encoding="utf-8") as f:
            f.write(timestamp + "\n")

    def already_downloaded(self, url):
        """downloaded.csvの3列目に指定urlと一致する行が存在するか判定する。"""
        if not self._path.exists():
            return False
        with open(self._path, newline="", encoding="utf-8") as f:
            reader = csv.reader(f)
            return any(len(row) == 3 and row[2] == url for row in reader)

    def record(self, title, src_url, dst_url):
        """末尾に <title>,<リンク元url>,<リンク先url> を1行追記する。"""
        with open(self._path, "a", newline="", encoding="utf-8") as f:
            csv.writer(f).writerow([title, src_url, dst_url])


class FilenameSanitizer:
    """タイトル文字列をファイル名として安全な文字列へ変換するユーティリティ。"""

    _FORBIDDEN_CHARS = re.compile(r'[\\/:*?"<>|]')
    _WHITESPACE = re.compile(r"\s+")
    _MAX_LENGTH = 255

    @staticmethod
    def sanitize(title, fallback):
        """
        OS上でファイル名に使用できない文字と空白文字を除去し、
        255文字以内に切り詰める。結果が空文字列になった場合は
        fallback をそのまま返す。
        """
        if not title:
            return fallback
        cleaned = FilenameSanitizer._FORBIDDEN_CHARS.sub("", title)
        cleaned = FilenameSanitizer._WHITESPACE.sub("", cleaned)
        cleaned = cleaned[:FilenameSanitizer._MAX_LENGTH]
        return cleaned if cleaned else fallback


# =====================================================================
# HTML解析
# =====================================================================

def extract_title(html, url):
    """
    HTMLから <title> 要素の文字列を取得する。
    title要素が無い／空の場合は、URLのpath末尾セグメント（拡張子除く）に
    フォールバックし、それも無ければドメイン名にフォールバックする。
    """
    soup = BeautifulSoup(html, "html.parser")
    if soup.title:
        text = soup.title.get_text(strip=True)
        if text:
            return text

    parsed = urlparse(url)
    path = parsed.path.rstrip("/")
    if path:
        last_segment = path.rsplit("/", 1)[-1]
        if "." in last_segment:
            return last_segment.rsplit(".", 1)[0]
        return last_segment
    return parsed.netloc


def extract_links(html, base_url):
    """
    HTML内の href / src 属性からリンクを収集し、base_url を基準に
    絶対URLへ変換する。http/https以外のスキーム（javascript:等）は除外し、
    重複も除去する。
    """
    soup = BeautifulSoup(html, "html.parser")
    seen = set()
    links = []
    for tag in soup.find_all(True):
        for attr_name in ("href", "src"):
            raw = tag.get(attr_name)
            if not raw:
                continue
            absolute = urljoin(base_url, raw)
            if urlparse(absolute).scheme not in ("http", "https"):
                continue
            if absolute in seen:
                continue
            seen.add(absolute)
            links.append(absolute)
    return links


# =====================================================================
# コンテンツ種別ごとのハンドラ
# =====================================================================

def handle_media(url, response, path_builder, downloaded_log, title, src_url):
    """
    画像・動画データを保存先パスへ逐次書き込みで保存する。
    downloaded.csvの3列目にurlが既に記録されている場合はダウンロードを
    スキップする。それ以外の場合はダウンロードを行い、downloaded.csvへ
    <title>,<リンク元url>,<リンク先url> を追記する。
    書き込み中に失敗した場合、中途半端なファイルが「既存ファイル」と
    誤認されないよう、一時ファイルに書き込んでから成功時のみ
    最終パスへリネームする。
    """
    if downloaded_log.already_downloaded(url):
        logging.info("スキップ（downloaded.csvに記録済み）: %s", url)
        return

    dest_path = path_builder.build(url)
    dest_path.parent.mkdir(parents=True, exist_ok=True)

    if dest_path.exists():
        logging.info("スキップ（既存ファイル）: %s", dest_path)
    else:
        tmp_path = dest_path.with_name(dest_path.name + ".part")
        try:
            with open(tmp_path, "wb") as f:
                for chunk in response.iter_content(chunk_size=8192):
                    f.write(chunk)
            tmp_path.replace(dest_path)
        except Exception:
            tmp_path.unlink(missing_ok=True)
            raise
        logging.info("保存完了: %s", dest_path)

    downloaded_log.record(title, src_url, url)


def handle_html(url, response, writer):
    """
    HTMLからtitleとリンクを抽出し、抽出したリンクの数だけ
    <title>,<リンク元url>,<リンク先url> のCSV行をstdoutへ出力する。
    今回取得したURL（url）が新たな「リンク元url」となる。

    response.text ではなく response.content（生バイト列）を渡し、
    BeautifulSoupの自動エンコーディング検出に委ねる。requestsは
    Content-Typeヘッダーにcharsetが無いレスポンスをISO-8859-1と
    誤判定することがあり、response.textをそのまま使うと日本語等の
    非ASCII文字が文字化けするため。
    """
    html = response.content
    domain = urlparse(url).netloc
    raw_title = extract_title(html, url)
    title = FilenameSanitizer.sanitize(raw_title, fallback=domain)

    for link in extract_links(html, url):
        writer.writerow([title, url, link])


def handle_unsupported(url, content_type):
    """非対応のContent-Typeをstderrへ警告ログとして記録するのみで処理をスキップする。"""
    logging.warning("非対応タイプ: %s (%s)", content_type, url)


# =====================================================================
# 入出力・オーケストレーション
# =====================================================================

def read_input_csv(path):
    """
    入力CSVを1行ずつ読み込み、(title, リンク元url, リンク先url) の
    タプルを順次返すジェネレータ。列数が3列でない行はWARNINGログを
    出してスキップする。
    """
    with open(path, newline="", encoding="utf-8") as f:
        reader = csv.reader(f)
        for line_no, row in enumerate(reader, start=1):
            if len(row) != 3:
                logging.warning(
                    "不正な行をスキップ(%d行目、列数=%d): %s",
                    line_no, len(row), row,
                )
                continue
            yield tuple(row)


def process_row(row, limiter, client, path_builder, writer, downloaded_log):
    """
    CSV1行を処理する。ドメインごとのレートリミットを適用したうえで
    3列目のURLへHTTPアクセスし、Content-Typeに応じて画像/動画保存・
    HTMLリンク抽出・非対応ログのいずれかへ振り分ける。
    1行の失敗が全体の処理を止めないよう、例外はこの関数内で処理する。
    """
    title, src_url, dst_url = row
    domain = urlparse(dst_url).netloc
    limiter.wait_if_needed(domain)

    try:
        response = client.get(dst_url)
        response.raise_for_status()
    except requests.exceptions.RequestException as exc:
        logging.error("アクセス失敗: %s (%s)", dst_url, exc)
        return

    content_type = response.headers.get("Content-Type", "")
    main_type = content_type.split(";")[0].strip().lower()

    try:
        if main_type.startswith("image/") or main_type.startswith("video/"):
            handle_media(dst_url, response, path_builder, downloaded_log,
                         title, src_url)
        elif main_type == "text/html":
            handle_html(dst_url, response, writer)
        else:
            handle_unsupported(dst_url, content_type)
    except (OSError, ValueError,
            requests.exceptions.RequestException) as exc:
        # OSError: ファイルI/Oエラー（ディスク容量不足など）
        # ValueError: パストラバーサル検出などの保存先検証エラー
        # RequestException: ストリーミング中の接続断など、
        #   raise_for_status()後に発生しうる通信エラー
        logging.error("処理失敗: %s (%s)", dst_url, exc)


# =====================================================================
# エントリーポイント
# =====================================================================

def setup_logger():
    """
    ログをstderrへ出力するよう設定する（stdoutはCSV出力専用とする）。
    Windows等、既定の文字コードがUTF-8でない環境でも日本語ログが
    文字化けしないよう、stderrの文字コードをUTF-8に固定する。
    """
    sys.stderr.reconfigure(encoding="utf-8")
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(message)s",
        stream=sys.stderr,
    )


def build_arg_parser():
    """コマンドライン引数パーサーを構築する。"""
    parser = argparse.ArgumentParser(
        description="画像・動画ファイルダウンローダー兼HTMLリンク抽出ツール"
    )
    parser.add_argument(
        "-i", "--input", dest="input", required=True,
        help="入力CSVファイルのパス（<title>,<リンク元url>,<リンク先url>）",
    )
    return parser


def main(argv=None):
    """
    エントリーポイント。CLI引数を解析し、入力CSVの各行を順に処理する。
    入力ファイルが存在しない場合はCRITICALログを出し、非ゼロの
    終了コードでプロセスを終了する。
    """
    parser = build_arg_parser()
    args = parser.parse_args(argv)

    setup_logger()

    input_path = Path(args.input)
    if not input_path.is_file():
        logging.critical("入力ファイルが見つかりません: %s", input_path)
        sys.exit(1)

    limiter = RateLimiter(interval=RATE_LIMIT_SECONDS)
    client = HttpClient(
        user_agent=USER_AGENT,
        timeout=REQUEST_TIMEOUT,
        retries=MAX_RETRIES,
    )
    path_builder = DownloadPathBuilder(root=DOWNLOAD_ROOT)
    downloaded_log = DownloadedLog(path=DOWNLOADED_LOG_PATH)
    # プログラム実行中、最初にdownloaded.csvを開いた際に1度だけ
    # セッション区切りの日時を記録する（画像・動画のダウンロード毎ではない）
    downloaded_log.mark_session()
    # 文字コードをUTF-8に固定し、csvの"\r\n"改行とテキストモードの
    # 改行変換が二重にならないよう newline="" を指定する
    sys.stdout.reconfigure(encoding="utf-8", newline="")
    writer = csv.writer(sys.stdout)

    try:
        for row in read_input_csv(input_path):
            process_row(row, limiter, client, path_builder, writer,
                        downloaded_log)
    except (OSError, UnicodeDecodeError, csv.Error) as exc:
        # ファイル自体の読み込み失敗（文字コード不正・権限エラー等）は
        # 行単位の失敗とは区別し、致命的エラーとして扱う
        logging.critical("入力CSVの読み込みに失敗しました: %s", exc)
        sys.exit(1)


if __name__ == "__main__":
    main()
