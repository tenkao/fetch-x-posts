import json
import sys
import tempfile
import types
import unittest
from argparse import Namespace
from pathlib import Path

import fetch_x_posts as fxp


class FetchXPostsTests(unittest.TestCase):
    def test_parse_jst_datetime_and_utc_query_format(self):
        date_range = fxp.parse_date_range("2026-06-06 16:30", "2026-06-06 21:00")

        self.assertEqual("2026-06-06T16:30:00+09:00", date_range.start_jst.isoformat())
        self.assertEqual("2026-06-06_07:30:00_UTC", date_range.start_utc_query)
        self.assertEqual("2026-06-06_12:00:00_UTC", date_range.end_utc_query)

    def test_normalize_hashtag(self):
        self.assertEqual("#猫の日", fxp.normalize_hashtag("猫の日"))
        self.assertEqual("#some_hash_tag", fxp.normalize_hashtag("#some_hash_tag"))

    def test_default_output_path_preserves_japanese_hashtag(self):
        start = fxp.parse_jst_datetime("2026-06-06 16:30")

        output = fxp.default_output_path("#猫の日", start)

        self.assertEqual(Path("x_posts_猫の日_20260606_1630.json"), output)
        self.assertEqual(Path("x_posts_猫の日_20260606_1630.temp.json"), fxp.default_temp_path(output))

    def test_build_query(self):
        query = fxp.build_query(
            "#some_hash_tag",
            "2026-06-06_07:30:00_UTC",
            "2026-06-06_12:00:00_UTC",
            "123",
        )

        self.assertEqual(
            "#some_hash_tag max_id:123",
            query,
        )

    def test_normalize_post(self):
        post = {
            "post_id": 123,
            "created_at": "2026-06-06T11:59:57Z",
            "author": {"name": "ユーザー名", "username": "@handle"},
            "text": "本文",
            "likes": "42",
            "retweets": 3,
            "replies": None,
            "quotes": "2",
            "media": [{"media_url_https": "https://example.com/image.jpg"}],
        }

        normalized = fxp.normalize_post(post)

        self.assertIsNotNone(normalized)
        self.assertEqual("123", normalized["id"])
        self.assertEqual("handle", normalized["username"])
        self.assertEqual("本文", normalized["content"])
        self.assertEqual(42, normalized["like_count"])
        self.assertEqual(3, normalized["repost_count"])
        self.assertEqual(0, normalized["reply_count"])
        self.assertEqual(2, normalized["quote_count"])
        self.assertEqual(["https://example.com/image.jpg"], normalized["media_urls"])
        self.assertEqual("https://x.com/handle/status/123", normalized["url"])

    def test_extract_posts_from_tool_call_result_json_string(self):
        response = {
            "choices": [
                {
                    "message": {
                        "tool_calls": [
                            {
                                "id": "call_123",
                                "type": "function",
                                "function": {
                                    "name": "x_search",
                                    "result": json.dumps({"posts": [{"id": "1", "text": "a"}]}),
                                }
                            }
                        ]
                    }
                }
            ]
        }

        posts = fxp.extract_posts(response)

        self.assertEqual([{"id": "1", "text": "a"}], posts)

    def test_extract_posts_does_not_return_tool_call_metadata(self):
        response = {
            "choices": [
                {
                    "message": {
                        "tool_calls": [
                            {
                                "id": "call_fake_post",
                                "type": "function",
                                "function": {
                                    "name": "x_search",
                                    "arguments": json.dumps(
                                        {
                                            "posts": [
                                                {
                                                    "id": "20632294",
                                                    "text": "actual post",
                                                    "created_at": "2026-06-06T11:59:57Z",
                                                }
                                            ]
                                        }
                                    ),
                                },
                            }
                        ]
                    }
                }
            ]
        }

        posts = fxp.extract_posts(response)

        self.assertEqual(
            [{"id": "20632294", "text": "actual post", "created_at": "2026-06-06T11:59:57Z"}],
            posts,
        )

    def test_id_only_metadata_does_not_look_like_post(self):
        self.assertFalse(fxp.looks_like_post({"id": "call_123"}))
        self.assertTrue(fxp.looks_like_post({"id": "123", "text": "actual post"}))

    def test_call_x_search_uses_xai_sdk_chat_helpers(self):
        chat_module = types.ModuleType("xai_sdk.chat")
        tools_module = types.ModuleType("xai_sdk.tools")
        chat_module.user = lambda content: {"kind": "user", "content": content}
        tools_module.x_search = lambda **kwargs: {"type": "x_search", **kwargs}

        class FakeConversation:
            def __init__(self):
                self.messages = []

            def append(self, message):
                self.messages.append(message)

            def sample(self):
                return {"messages": self.messages}

        class FakeChat:
            def __init__(self):
                self.created_with = None
                self.conversation = FakeConversation()

            def create(self, **kwargs):
                self.created_with = kwargs
                return self.conversation

        class FakeClient:
            def __init__(self):
                self.chat = FakeChat()

        old_modules = {name: sys.modules.get(name) for name in ("xai_sdk.chat", "xai_sdk.tools")}
        sys.modules["xai_sdk.chat"] = chat_module
        sys.modules["xai_sdk.tools"] = tools_module
        try:
            client = FakeClient()
            date_range = fxp.parse_date_range("2026-06-06 16:30", "2026-06-06 21:00")
            response = fxp.call_x_search(client, "grok-4.3", "#猫の日", 100, date_range, "Top")
        finally:
            for name, old_module in old_modules.items():
                if old_module is None:
                    sys.modules.pop(name, None)
                else:
                    sys.modules[name] = old_module

        self.assertEqual(
            {
                "model": "grok-4.3",
                "tools": [
                    {
                        "type": "x_search",
                        "from_date": date_range.start_utc,
                        "to_date": date_range.end_utc,
                    }
                ],
            },
            client.chat.created_with,
        )
        self.assertEqual("user", response["messages"][0]["kind"])
        self.assertIn("#猫の日", response["messages"][0]["content"])
        self.assertIn("検索モード: Top", response["messages"][0]["content"])
        self.assertIn("100", response["messages"][0]["content"])

    def test_debug_response_data_includes_common_response_fields(self):
        class FakeResponse:
            content = "回答本文"
            citations = ["https://x.com/i/status/123"]
            inline_citations = []

        data = fxp.debug_response_data(FakeResponse())

        self.assertEqual("回答本文", data["content"])
        self.assertEqual(["https://x.com/i/status/123"], data["citations"])
        self.assertIn("plain", data)
        self.assertIn("json_safe", data)

    def test_debug_response_data_parses_json_string_citations(self):
        class FakeResponse:
            content = "該当するXポストは見つかりませんでした。"
            citations = '["https://x.com/i/status/123"]'
            inline_citations = []

        data = fxp.debug_response_data(FakeResponse())

        self.assertEqual(["https://x.com/i/status/123"], data["citations"])

    def test_empty_search_response_detection(self):
        class FakeResponse:
            content = "該当するXポストは見つかりませんでした。"
            citations = "[]"

        self.assertTrue(fxp.is_empty_search_response(FakeResponse()))

    def test_empty_search_response_detection_requires_no_citations(self):
        class FakeResponse:
            content = "該当するXポストは見つかりませんでした。"
            citations = '["https://x.com/i/status/123"]'

        self.assertFalse(fxp.is_empty_search_response(FakeResponse()))

    def test_resume_file_condition_mismatch_raises(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            temp_path = Path(temp_dir) / "resume.temp.json"
            output_path = Path(temp_dir) / "out.json"
            date_range = fxp.parse_date_range("2026-06-06 16:30", "2026-06-06 21:00")
            config = fxp.AppConfig(
                hashtag="#猫の日",
                date_range=date_range,
                output_path=output_path,
                temp_path=temp_path,
                limit=100,
                model="grok-4.3",
                search_mode="Latest",
                sleep_seconds=0,
                max_retries=0,
                save_every=100,
                no_resume=False,
                debug_response_path=None,
                api_key="dummy",
            )
            bad_data = {
                "version": 1,
                "hashtag": "#別タグ",
                "start_utc": date_range.start_utc_query,
                "end_utc": date_range.end_utc_query,
                "max_id": None,
                "seen_ids": [],
                "posts": [],
            }
            temp_path.write_text(json.dumps(bad_data), encoding="utf-8")

            with self.assertRaises(fxp.ResumeError):
                fxp.load_resume_state(config)

    def test_build_config_generates_default_paths(self):
        args = Namespace(
            hashtag="#猫の日",
            start_jst="2026-06-06 16:30",
            end_jst="2026-06-06 21:00",
            output=None,
            temp=None,
            limit=100,
            model="grok-4.3",
            search_mode="Latest",
            sleep=1.5,
            max_retries=5,
            save_every=100,
            no_resume=False,
            debug_response=None,
        )
        old_value = fxp.os.environ.get("XAI_API_KEY")
        fxp.os.environ["XAI_API_KEY"] = "dummy"
        try:
            config = fxp.build_config(args)
        finally:
            if old_value is None:
                fxp.os.environ.pop("XAI_API_KEY", None)
            else:
                fxp.os.environ["XAI_API_KEY"] = old_value

        self.assertEqual(Path("x_posts_猫の日_20260606_1630.json"), config.output_path)
        self.assertEqual(Path("x_posts_猫の日_20260606_1630.temp.json"), config.temp_path)

    def test_build_config_accepts_debug_response_path(self):
        args = Namespace(
            hashtag="#猫の日",
            start_jst="2026-06-06 16:30",
            end_jst="2026-06-06 21:00",
            output=None,
            temp=None,
            limit=100,
            model="grok-4.3",
            search_mode="Latest",
            sleep=1.5,
            max_retries=5,
            save_every=100,
            no_resume=False,
            debug_response="debug_response.json",
        )
        old_value = fxp.os.environ.get("XAI_API_KEY")
        fxp.os.environ["XAI_API_KEY"] = "dummy"
        try:
            config = fxp.build_config(args)
        finally:
            if old_value is None:
                fxp.os.environ.pop("XAI_API_KEY", None)
            else:
                fxp.os.environ["XAI_API_KEY"] = old_value

        self.assertEqual(Path("debug_response.json"), config.debug_response_path)


if __name__ == "__main__":
    unittest.main()
