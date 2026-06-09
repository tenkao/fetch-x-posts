from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
from dataclasses import dataclass
from datetime import datetime, timezone, timedelta
from pathlib import Path
from typing import Any


JST = timezone(timedelta(hours=9))
UTC = timezone.utc
RESUME_VERSION = 1
DEFAULT_MODEL = "grok-4.3"
DEFAULT_LIMIT = 100
DEFAULT_SLEEP_SECONDS = 1.5
DEFAULT_MAX_RETRIES = 5
DEFAULT_SAVE_EVERY = 100
SEARCH_MODES = ("Latest", "Top")


class ConfigError(ValueError):
    pass


class ResumeError(ValueError):
    pass


@dataclass(frozen=True)
class DateRange:
    start_jst: datetime
    end_jst: datetime

    @property
    def start_utc(self) -> datetime:
        return self.start_jst.astimezone(UTC)

    @property
    def end_utc(self) -> datetime:
        return self.end_jst.astimezone(UTC)

    @property
    def start_utc_query(self) -> str:
        return format_utc_query_datetime(self.start_utc)

    @property
    def end_utc_query(self) -> str:
        return format_utc_query_datetime(self.end_utc)


@dataclass(frozen=True)
class AppConfig:
    hashtag: str
    date_range: DateRange
    output_path: Path
    temp_path: Path
    limit: int
    model: str
    search_mode: str
    sleep_seconds: float
    max_retries: int
    save_every: int
    no_resume: bool
    debug_response_path: Path | None
    api_key: str


@dataclass
class FetchState:
    posts: list[dict[str, Any]]
    seen_ids: set[str]
    max_id: str | None = None
    pages_completed: int = 0


def parse_jst_datetime(value: str) -> datetime:
    value = value.strip()
    formats = ("%Y-%m-%d %H:%M", "%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M", "%Y-%m-%dT%H:%M:%S")
    for fmt in formats:
        try:
            parsed = datetime.strptime(value, fmt)
            return parsed.replace(tzinfo=JST)
        except ValueError:
            continue
    raise ConfigError(f"日時形式が不正です: {value!r}。例: '2026-06-06 16:30'")


def parse_date_range(start_jst: str, end_jst: str) -> DateRange:
    start = parse_jst_datetime(start_jst)
    end = parse_jst_datetime(end_jst)
    if start >= end:
        raise ConfigError("--start-jst は --end-jst より前の日時を指定してください。")
    return DateRange(start_jst=start, end_jst=end)


def format_utc_query_datetime(value: datetime) -> str:
    return value.astimezone(UTC).strftime("%Y-%m-%d_%H:%M:%S_UTC")


def normalize_hashtag(value: str) -> str:
    stripped = value.strip()
    if not stripped:
        raise ConfigError("--hashtag には空でない値を指定してください。")
    return stripped if stripped.startswith("#") else f"#{stripped}"


def filename_hashtag_part(hashtag: str) -> str:
    without_hash = hashtag[1:] if hashtag.startswith("#") else hashtag
    normalized = re.sub(r"[^\w\u3040-\u30ff\u3400-\u9fff]+", "_", without_hash, flags=re.UNICODE)
    normalized = re.sub(r"_+", "_", normalized).strip("_")
    return normalized or "hashtag"


def default_output_path(hashtag: str, start_jst: datetime) -> Path:
    tag_part = filename_hashtag_part(hashtag)
    date_part = start_jst.strftime("%Y%m%d_%H%M")
    return Path(f"x_posts_{tag_part}_{date_part}.json")


def default_temp_path(output_path: Path) -> Path:
    if output_path.suffix == ".json":
        return output_path.with_suffix(".temp.json")
    return output_path.with_name(f"{output_path.name}.temp.json")


def build_query(hashtag: str, start_utc_query: str, end_utc_query: str, max_id: str | None = None) -> str:
    query = hashtag
    if max_id:
        query += f" max_id:{max_id}"
    return query


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="指定ハッシュタグとJST日時範囲に一致するXポストをJSONへ保存します。")
    parser.add_argument("--hashtag", required=True, help="検索するハッシュタグ。# の有無はどちらでも可。")
    parser.add_argument("--start-jst", required=True, help="JST開始日時。例: '2026-06-06 16:30'")
    parser.add_argument("--end-jst", required=True, help="JST終了日時。例: '2026-06-06 21:00'")
    parser.add_argument("--output", help="最終JSONの保存先。省略時は自動生成。")
    parser.add_argument("--temp", help="途中保存JSONの保存先。省略時は出力ファイル名から自動生成。")
    parser.add_argument("--limit", type=int, default=DEFAULT_LIMIT, help=f"1回あたりの取得件数。デフォルト: {DEFAULT_LIMIT}")
    parser.add_argument("--model", default=DEFAULT_MODEL, help=f"使用モデル。デフォルト: {DEFAULT_MODEL}")
    parser.add_argument("--search-mode", choices=SEARCH_MODES, default="Latest", help="X検索モード。デフォルト: Latest")
    parser.add_argument("--sleep", type=float, default=DEFAULT_SLEEP_SECONDS, help=f"API呼び出し間隔秒。デフォルト: {DEFAULT_SLEEP_SECONDS}")
    parser.add_argument("--max-retries", type=int, default=DEFAULT_MAX_RETRIES, help=f"APIエラー時の最大リトライ回数。デフォルト: {DEFAULT_MAX_RETRIES}")
    parser.add_argument("--save-every", type=int, default=DEFAULT_SAVE_EVERY, help=f"一時保存の件数目安。デフォルト: {DEFAULT_SAVE_EVERY}")
    parser.add_argument("--no-resume", action="store_true", help="一時ファイルが存在しても再開せず新規取得する。")
    parser.add_argument("--debug-response", help="最初のAPIレスポンスを指定パスにJSON保存する。レスポンス形状の調査用。")
    return parser.parse_args(argv)


def build_config(args: argparse.Namespace) -> AppConfig:
    hashtag = normalize_hashtag(args.hashtag)
    date_range = parse_date_range(args.start_jst, args.end_jst)
    output_path = Path(args.output) if args.output else default_output_path(hashtag, date_range.start_jst)
    temp_path = Path(args.temp) if args.temp else default_temp_path(output_path)
    api_key = os.environ.get("XAI_API_KEY", "").strip()

    if not api_key:
        raise ConfigError("環境変数 XAI_API_KEY を設定してください。")
    if args.limit <= 0:
        raise ConfigError("--limit は1以上を指定してください。")
    if args.sleep < 0:
        raise ConfigError("--sleep は0以上を指定してください。")
    if args.max_retries < 0:
        raise ConfigError("--max-retries は0以上を指定してください。")
    if args.save_every <= 0:
        raise ConfigError("--save-every は1以上を指定してください。")

    return AppConfig(
        hashtag=hashtag,
        date_range=date_range,
        output_path=output_path,
        temp_path=temp_path,
        limit=args.limit,
        model=args.model,
        search_mode=args.search_mode,
        sleep_seconds=args.sleep,
        max_retries=args.max_retries,
        save_every=args.save_every,
        no_resume=args.no_resume,
        debug_response_path=Path(args.debug_response) if args.debug_response else None,
        api_key=api_key,
    )


def json_safe(value: Any) -> Any:
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    if isinstance(value, dict):
        return {str(k): json_safe(v) for k, v in value.items()}
    if isinstance(value, (list, tuple, set)):
        return [json_safe(item) for item in value]
    if hasattr(value, "model_dump"):
        return json_safe(value.model_dump())
    if hasattr(value, "dict") and callable(value.dict):
        try:
            return json_safe(value.dict())
        except TypeError:
            pass
    if hasattr(value, "to_dict") and callable(value.to_dict):
        return json_safe(value.to_dict())
    return str(value)


def to_plain(value: Any, depth: int = 0, max_depth: int = 8) -> Any:
    if depth > max_depth:
        return None
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    if isinstance(value, dict):
        return {str(k): to_plain(v, depth + 1, max_depth) for k, v in value.items()}
    if isinstance(value, (list, tuple, set)):
        return [to_plain(item, depth + 1, max_depth) for item in value]
    if hasattr(value, "model_dump"):
        try:
            return to_plain(value.model_dump(), depth + 1, max_depth)
        except Exception:
            pass
    if hasattr(value, "dict") and callable(value.dict):
        try:
            return to_plain(value.dict(), depth + 1, max_depth)
        except Exception:
            pass
    if hasattr(value, "to_dict") and callable(value.to_dict):
        try:
            return to_plain(value.to_dict(), depth + 1, max_depth)
        except Exception:
            pass

    attrs: dict[str, Any] = {}
    for name in ("tool_calls", "choices", "function", "name", "result", "arguments", "message", "content", "data", "posts", "results"):
        if hasattr(value, name):
            try:
                attrs[name] = to_plain(getattr(value, name), depth + 1, max_depth)
            except Exception:
                continue
    return attrs or str(value)


def parse_json_text(value: str) -> Any | None:
    stripped = value.strip()
    if not stripped or stripped[0] not in "[{":
        return None
    try:
        return json.loads(stripped)
    except json.JSONDecodeError:
        return None


def json_safe_with_parsed_json_text(value: Any) -> Any:
    safe = json_safe(value)
    if isinstance(safe, str):
        parsed = parse_json_text(safe)
        return parsed if parsed is not None else safe
    return safe


def response_content(response: Any) -> str:
    content = getattr(response, "content", "")
    return content if isinstance(content, str) else str(content or "")


def response_citations(response: Any) -> list[Any]:
    if not hasattr(response, "citations"):
        return []
    citations = json_safe_with_parsed_json_text(getattr(response, "citations"))
    return citations if isinstance(citations, list) else []


def is_empty_search_response(response: Any) -> bool:
    content = response_content(response)
    if response_citations(response):
        return False
    empty_markers = (
        "見つかりませんでした",
        "該当するXポストは見つかりません",
        "該当するポストは見つかりません",
        "no matching",
        "no relevant",
        "no x posts",
        "no posts",
        "not found",
    )
    content_lower = content.lower()
    return any(marker in content_lower for marker in empty_markers)


def looks_like_post(value: Any) -> bool:
    if not isinstance(value, dict):
        return False
    keys = set(value)
    id_keys = {"id", "post_id", "tweet_id", "rest_id"}
    post_evidence_keys = {
        "text",
        "content",
        "full_text",
        "body",
        "timestamp",
        "created_at",
        "createdAt",
        "date",
        "time",
        "author",
        "author_name",
        "user",
        "username",
        "screen_name",
        "handle",
        "url",
        "link",
        "permalink",
        "like_count",
        "likes",
        "favorite_count",
        "repost_count",
        "retweet_count",
        "reply_count",
        "quote_count",
        "media",
        "media_urls",
        "attachments",
        "entities",
        "legacy",
    }
    tool_call_keys = {"function", "tool_calls"}
    tool_function_keys = {"name", "arguments", "result"}
    if keys & tool_call_keys:
        return False
    if "type" in keys and keys & tool_function_keys:
        return False
    return bool(keys & id_keys) and bool(keys & post_evidence_keys)


def extract_posts(response: Any) -> list[dict[str, Any]]:
    plain = to_plain(response)
    found: list[dict[str, Any]] = []

    def walk(node: Any, parent_key: str | None = None) -> None:
        if isinstance(node, str):
            parsed = parse_json_text(node)
            if parsed is not None:
                walk(parsed, parent_key=parent_key)
            return

        if isinstance(node, list):
            if parent_key == "tool_calls":
                for item in node:
                    walk(item)
                return
            post_items = [item for item in node if looks_like_post(item)]
            if post_items:
                found.extend(post_items)
                if parent_key in {"posts", "data", "results"}:
                    return
            for item in node:
                walk(item)
            return

        if not isinstance(node, dict):
            return

        for key in ("posts", "data", "results"):
            value = node.get(key)
            if isinstance(value, list) and any(looks_like_post(item) for item in value):
                found.extend(item for item in value if looks_like_post(item))

        for key in ("result", "arguments", "content", "output", "text"):
            if key in node:
                walk(node[key], parent_key=key)

        for key, value in node.items():
            if isinstance(value, (dict, list)):
                walk(value, parent_key=key)

    walk(plain)

    unique_posts: list[dict[str, Any]] = []
    seen_object_ids: set[int] = set()
    for post in found:
        object_id = id(post)
        if object_id in seen_object_ids:
            continue
        seen_object_ids.add(object_id)
        unique_posts.append(post)
    return unique_posts


def first_value(source: dict[str, Any], keys: tuple[str, ...]) -> Any:
    for key in keys:
        if key in source and source[key] not in (None, ""):
            return source[key]
    return None


def nested_first_value(source: Any, paths: tuple[tuple[str, ...], ...]) -> Any:
    for path in paths:
        node = source
        for part in path:
            if isinstance(node, dict) and part in node:
                node = node[part]
            else:
                node = None
                break
        if node not in (None, ""):
            return node
    return None


def extract_post_id(post: dict[str, Any]) -> str | None:
    value = first_value(post, ("id", "post_id", "tweet_id", "rest_id"))
    if value is None:
        value = nested_first_value(post, (("legacy", "id_str"), ("tweet", "id"), ("post", "id")))
    if value is None:
        return None
    post_id = str(value).strip()
    return post_id or None


def normalize_username(value: Any) -> str | None:
    if value is None:
        return None
    username = str(value).strip()
    if not username:
        return None
    return username[1:] if username.startswith("@") else username


def normalize_count(value: Any) -> int:
    if value in (None, ""):
        return 0
    try:
        return int(value)
    except (TypeError, ValueError):
        return 0


def normalize_timestamp(value: Any) -> str | None:
    if value in (None, ""):
        return None
    if isinstance(value, (int, float)):
        try:
            return datetime.fromtimestamp(value, tz=UTC).isoformat().replace("+00:00", "Z")
        except (OverflowError, OSError, ValueError):
            return None

    text = str(value).strip()
    if not text:
        return None
    if text.endswith("Z"):
        return text

    for fmt in ("%a %b %d %H:%M:%S %z %Y", "%Y-%m-%d %H:%M:%S%z", "%Y-%m-%dT%H:%M:%S%z"):
        try:
            return datetime.strptime(text, fmt).astimezone(UTC).isoformat().replace("+00:00", "Z")
        except ValueError:
            continue

    try:
        normalized = text.replace("Z", "+00:00")
        parsed = datetime.fromisoformat(normalized)
        if parsed.tzinfo is None:
            return parsed.replace(tzinfo=UTC).isoformat().replace("+00:00", "Z")
        return parsed.astimezone(UTC).isoformat().replace("+00:00", "Z")
    except ValueError:
        return text


def extract_media_urls(post: dict[str, Any]) -> list[str]:
    urls: list[str] = []

    def add_url(value: Any) -> None:
        if isinstance(value, str) and value.startswith(("http://", "https://")) and value not in urls:
            urls.append(value)

    media = first_value(post, ("media_urls", "media", "attachments", "entities"))
    if isinstance(media, list):
        for item in media:
            if isinstance(item, str):
                add_url(item)
            elif isinstance(item, dict):
                for key in ("url", "media_url", "media_url_https", "preview_image_url"):
                    add_url(item.get(key))
    elif isinstance(media, dict):
        for key in ("url", "media_url", "media_url_https", "preview_image_url"):
            add_url(media.get(key))
        nested_media = media.get("media")
        if isinstance(nested_media, list):
            for item in nested_media:
                if isinstance(item, dict):
                    for key in ("url", "media_url", "media_url_https", "preview_image_url"):
                        add_url(item.get(key))

    return urls


def normalize_post(post: dict[str, Any]) -> dict[str, Any] | None:
    post_id = extract_post_id(post)
    if not post_id:
        return None

    username = normalize_username(
        first_value(post, ("username", "user_name", "screen_name", "handle"))
        or nested_first_value(post, (("author", "username"), ("author", "screen_name"), ("user", "screen_name"), ("user", "username")))
    )
    url = first_value(post, ("url", "link", "permalink"))
    if not url and username:
        url = f"https://x.com/{username}/status/{post_id}"

    content = first_value(post, ("content", "text", "full_text", "body")) or ""
    author_name = (
        first_value(post, ("author_name", "name", "display_name"))
        or nested_first_value(post, (("author", "name"), ("author", "display_name"), ("user", "name")))
    )
    timestamp = normalize_timestamp(
        first_value(post, ("timestamp", "created_at", "createdAt", "date", "time"))
        or nested_first_value(post, (("legacy", "created_at"),))
    )

    return {
        "id": post_id,
        "timestamp": timestamp,
        "author_name": author_name,
        "username": username,
        "content": str(content),
        "like_count": normalize_count(first_value(post, ("like_count", "likes", "favorite_count", "favorites"))),
        "repost_count": normalize_count(first_value(post, ("repost_count", "retweet_count", "retweets", "reposts"))),
        "reply_count": normalize_count(first_value(post, ("reply_count", "replies", "comments"))),
        "quote_count": normalize_count(first_value(post, ("quote_count", "quotes"))),
        "media_urls": extract_media_urls(post),
        "url": url,
        "raw": json_safe(post),
    }


def min_numeric_post_id(post_ids: list[str]) -> str | None:
    numeric_ids = [post_id for post_id in post_ids if post_id.isdigit()]
    if numeric_ids:
        return str(min(int(post_id) for post_id in numeric_ids))
    return min(post_ids) if post_ids else None


def utc_now_iso() -> str:
    return datetime.now(tz=UTC).isoformat().replace("+00:00", "Z")


def save_json(path: Path, data: dict[str, Any]) -> None:
    with path.open("w", encoding="utf-8") as file:
        json.dump(data, file, ensure_ascii=False, indent=2)
        file.write("\n")


def debug_response_data(response: Any) -> dict[str, Any]:
    fields: dict[str, Any] = {
        "content": None,
        "citations": None,
        "inline_citations": None,
        "tool_calls": None,
        "plain": to_plain(response, max_depth=12),
        "json_safe": json_safe(response),
    }
    for field in ("content", "citations", "inline_citations", "tool_calls"):
        if hasattr(response, field):
            try:
                fields[field] = json_safe_with_parsed_json_text(getattr(response, field))
            except Exception as exc:
                fields[field] = f"<failed to serialize {field}: {exc}>"
    return fields


def save_resume_state(config: AppConfig, state: FetchState) -> None:
    data = {
        "version": RESUME_VERSION,
        "hashtag": config.hashtag,
        "start_utc": config.date_range.start_utc_query,
        "end_utc": config.date_range.end_utc_query,
        "max_id": state.max_id,
        "seen_ids": sorted(state.seen_ids),
        "posts": state.posts,
        "pages_completed": state.pages_completed,
        "updated_at": utc_now_iso(),
    }
    save_json(config.temp_path, data)


def load_resume_state(config: AppConfig) -> FetchState:
    try:
        with config.temp_path.open("r", encoding="utf-8") as file:
            data = json.load(file)
    except json.JSONDecodeError as exc:
        raise ResumeError(f"一時ファイルが壊れています: {config.temp_path}") from exc

    if data.get("version") != RESUME_VERSION:
        raise ResumeError(f"一時ファイルのversionが不明です: {data.get('version')!r}")

    expected = {
        "hashtag": config.hashtag,
        "start_utc": config.date_range.start_utc_query,
        "end_utc": config.date_range.end_utc_query,
    }
    for key, value in expected.items():
        if data.get(key) != value:
            raise ResumeError(
                f"一時ファイルの {key} が今回の指定と一致しません。"
                f" --no-resume または別の --temp を指定してください。"
            )

    posts = data.get("posts")
    seen_ids = data.get("seen_ids")
    if not isinstance(posts, list) or not isinstance(seen_ids, list):
        raise ResumeError("一時ファイルの posts または seen_ids が不正です。")

    return FetchState(
        posts=[post for post in posts if isinstance(post, dict)],
        seen_ids={str(post_id) for post_id in seen_ids},
        max_id=str(data["max_id"]) if data.get("max_id") else None,
        pages_completed=normalize_count(data.get("pages_completed")),
    )


def build_final_data(config: AppConfig, posts: list[dict[str, Any]]) -> dict[str, Any]:
    base_query = build_query(config.hashtag, config.date_range.start_utc_query, config.date_range.end_utc_query)
    return {
        "query": base_query,
        "hashtag": config.hashtag,
        "start_jst": config.date_range.start_jst.isoformat(),
        "end_jst": config.date_range.end_jst.isoformat(),
        "start_utc": config.date_range.start_utc.isoformat(),
        "end_utc": config.date_range.end_utc.isoformat(),
        "total": len(posts),
        "fetched_at": utc_now_iso(),
        "posts": posts,
    }


def create_xai_client(api_key: str) -> Any:
    try:
        from xai_sdk import Client
    except ImportError as exc:
        raise RuntimeError("xai-sdk が見つかりません。`pip install xai-sdk` を実行してください。") from exc
    return Client(api_key=api_key)


def call_x_search(client: Any, model: str, query: str, limit: int, date_range: DateRange, search_mode: str) -> Any:
    try:
        from xai_sdk.chat import user
        from xai_sdk.tools import x_search
    except ImportError as exc:
        raise RuntimeError("xai-sdk の chat/tools モジュールが見つかりません。`pip install -U xai-sdk` を実行してください。") from exc

    chat = client.chat.create(
        model=model,
        tools=[x_search(from_date=date_range.start_utc, to_date=date_range.end_utc)],
    )
    chat.append(
        user(
            f"次の検索条件に一致するXポストを{search_mode}順で取得してください。\n"
            f"検索条件: {query}\n"
            f"検索モード: {search_mode}\n"
            f"最大件数の目安: {limit}件"
        )
    )
    return chat.sample()


def print_start_log(config: AppConfig) -> None:
    print("取得開始")
    print(f"- ハッシュタグ: {config.hashtag}")
    print(f"- JST範囲: {config.date_range.start_jst.isoformat()} から {config.date_range.end_jst.isoformat()}")
    print(f"- UTC範囲: {config.date_range.start_utc_query} から {config.date_range.end_utc_query}")
    print(f"- 出力ファイル: {config.output_path}")
    print(f"- 一時ファイル: {config.temp_path}")


def fetch_posts(config: AppConfig) -> int:
    print_start_log(config)

    if config.temp_path.exists() and not config.no_resume:
        state = load_resume_state(config)
        print(f"再開: {config.temp_path} から {len(state.posts)} 件、max_id={state.max_id} を読み込みました。")
    else:
        state = FetchState(posts=[], seen_ids=set())

    client = create_xai_client(config.api_key)
    exit_code = 0
    end_reason = ""
    new_since_save = 0

    while True:
        page = state.pages_completed + 1
        query = build_query(config.hashtag, config.date_range.start_utc_query, config.date_range.end_utc_query, state.max_id)

        response = None
        for attempt in range(config.max_retries + 1):
            try:
                response = call_x_search(client, config.model, query, config.limit, config.date_range, config.search_mode)
                if page == 1 and config.debug_response_path:
                    save_json(config.debug_response_path, debug_response_data(response))
                    print(f"デバッグレスポンスを保存しました: {config.debug_response_path}")
                break
            except Exception as exc:
                if attempt >= config.max_retries:
                    print(f"APIエラー: リトライ上限に達しました。最後のエラー: {exc}", file=sys.stderr)
                    save_resume_state(config, state)
                    return 1
                wait_seconds = 5 * (2**attempt)
                print(f"APIエラー: retry {attempt + 1}/{config.max_retries}: {exc}", file=sys.stderr)
                print(f"{wait_seconds}秒後に再試行します。", file=sys.stderr)
                time.sleep(wait_seconds)

        raw_posts = extract_posts(response)
        if not raw_posts:
            if is_empty_search_response(response):
                end_reason = "検索結果が0件でした。"
            else:
                end_reason = "APIレスポンスからポストが抽出できませんでした。"
            break

        new_posts: list[dict[str, Any]] = []
        page_post_ids: list[str] = []
        for raw_post in raw_posts:
            normalized = normalize_post(raw_post)
            if normalized is None:
                continue
            post_id = normalized["id"]
            page_post_ids.append(post_id)
            if post_id in state.seen_ids:
                continue
            state.seen_ids.add(post_id)
            state.posts.append(normalized)
            new_posts.append(normalized)

        next_max_id = min_numeric_post_id(page_post_ids)
        state.pages_completed = page
        if next_max_id:
            state.max_id = next_max_id

        new_since_save += len(new_posts)
        save_resume_state(config, state)
        new_since_save = 0 if new_since_save >= config.save_every else new_since_save

        print(
            f"ページ {page}: API取得 {len(raw_posts)} 件、"
            f"新規追加 {len(new_posts)} 件、合計 {len(state.posts)} 件、次の max_id={state.max_id}"
        )

        if not new_posts:
            end_reason = "レスポンス内に新規Post IDがありませんでした。"
            break
        if not next_max_id:
            end_reason = "次ページ用の max_id を更新できませんでした。"
            break

        if config.sleep_seconds:
            time.sleep(config.sleep_seconds)

    final_data = build_final_data(config, state.posts)
    save_json(config.output_path, final_data)
    if config.temp_path.exists():
        config.temp_path.unlink()

    print("取得終了")
    print(f"- 終了理由: {end_reason}")
    print(f"- 合計件数: {len(state.posts)}")
    print(f"- 保存先: {config.output_path}")
    return exit_code


def main(argv: list[str] | None = None) -> int:
    try:
        args = parse_args(argv)
        config = build_config(args)
        return fetch_posts(config)
    except (ConfigError, ResumeError) as exc:
        print(f"設定エラー: {exc}", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        print("中断しました。", file=sys.stderr)
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
