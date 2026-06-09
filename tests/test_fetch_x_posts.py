import json
import tempfile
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
            "#some_hash_tag since:2026-06-06_07:30:00_UTC until:2026-06-06_12:00:00_UTC max_id:123",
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
                                    "name": "x_keyword_search",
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
                                    "name": "x_keyword_search",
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
                model="grok-4.3-fast",
                sleep_seconds=0,
                max_retries=0,
                save_every=100,
                no_resume=False,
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
            model="grok-4.3-fast",
            sleep=1.5,
            max_retries=5,
            save_every=100,
            no_resume=False,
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


if __name__ == "__main__":
    unittest.main()
