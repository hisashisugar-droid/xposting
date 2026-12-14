import io
import json
import unittest
from contextlib import ExitStack
from unittest.mock import MagicMock, patch
from urllib.error import HTTPError, URLError

import openai_post_review as review
import post_new_episode as post


DESCRIPTION = (
    "企画書の文章を書く。若いうちに試行錯誤して覚えていた仕事が、今はAIに頼めば形になってしまう。"
    "AIに任せる仕事こそ、自分でもできる力が必要ではないか。"
    "そうでなければ、仕上がりの良し悪しを判断できない。"
    "AIに頼る前に身につけたいスキルと、若手の育て方を考えます。"
)
EPISODE = {
    "guid": "test-294", "title": "AIに丸投げする若手、どう育てる？ #294",
    "description": DESCRIPTION, "pub_date": "Sun, 13 Dec 2026 21:30:00 GMT",
}
SPOTIFY = "https://open.spotify.com/episode/test"
APPLE = "https://podcasts.apple.com/jp/podcast/id1630515609?i=123"
GOOD_HOOK = (
    "AIで企画書は形になる。でも、自分で書けなければ、出来の良し悪しをどう判断するのか。"
    "AIに任せる前に身につけたい力と、若手の育て方を考えます。"
)


def compose(hook: str) -> str:
    return post._compose_post_text(hook, post.post_display_title(EPISODE["title"]), SPOTIFY, APPLE)


def verdict(passed: bool = True) -> dict:
    return {
        "checks": {
            name: {"passed": passed, "reason": "判断力と育成のつながりを具体的に示している"}
            for name in review.CRITERIA
        },
        "source_evidence": ["仕上がりの良し悪しを判断できない"],
        "listener_interest": "AIに任せる前にどんな力を身につけるか",
    }


class ReviewFlowTests(unittest.TestCase):
    def setUp(self):
        self.env = patch.dict(post.os.environ, {"OPENAI_API_KEY": "test-key"}, clear=True)
        self.env.start()
        self.addCleanup(self.env.stop)

    def test_weak_post_is_rewritten_and_separately_reviewed(self):
        draft = compose("企画書の文章を書く。")
        with patch.object(
            review, "request_json", side_effect=[verdict(False), {"hook": GOOD_HOOK}, verdict()]
        ) as api:
            state = {}
            text = post.review_episode_post(EPISODE, draft, SPOTIFY, APPLE, state)
        self.assertEqual(text, compose(GOOD_HOOK))
        self.assertEqual([c.args[0] for c in api.call_args_list], ["review", "rewrite", "review"])
        self.assertEqual(api.call_args_list[-1].args[1]["candidate"], text)
        self.assertEqual(state["post_review"]["text"], text)
        self.assertEqual(state["post_review"]["status"], "approved")

    def test_one_failed_criterion_cannot_be_overridden_by_other_passes(self):
        failed = verdict()
        failed["checks"]["listening_reason"]["passed"] = False
        with patch.object(
            review, "request_json", side_effect=[failed, {"hook": GOOD_HOOK}] * 2 + [failed]
        ) as api:
            state = {}
            with self.assertRaises(review.PostReviewError):
                post.review_episode_post(EPISODE, compose(GOOD_HOOK), SPOTIFY, APPLE, state)
        self.assertEqual(api.call_count, 5)
        self.assertEqual(state["post_review"]["status"], "held")

    def test_overweight_rewrite_is_not_accepted_even_if_model_approves(self):
        with patch.object(
            review, "request_json",
            side_effect=[verdict(False), {"hook": "長" * 300 + "。"}, verdict(), {"hook": GOOD_HOOK}, verdict()],
        ) as api:
            text = post.review_episode_post(EPISODE, compose("企画書の文章を書く。"), SPOTIFY, APPLE, {})
        self.assertEqual(text, compose(GOOD_HOOK))
        self.assertIn("280", " ".join(api.call_args_list[3].args[1]["issues"]))
        self.assertGreater(api.call_args_list[3].args[1]["hook_character_budget"], 0)
        self.assertIn("現在", " ".join(api.call_args_list[3].args[1]["issues"]))

    def test_incomplete_sentence_is_rewritten(self):
        with patch.object(
            review, "request_json", side_effect=[verdict(), {"hook": GOOD_HOOK}, verdict()]
        ) as api:
            post.review_episode_post(EPISODE, compose("AIに任せる前に"), SPOTIFY, APPLE, {})
        self.assertIn("文末", " ".join(api.call_args_list[1].args[1]["issues"]))

    def test_rewrite_cannot_change_links_title_or_hashtag(self):
        bad_hook = GOOD_HOOK + "\nhttps://example.com/wrong"
        with patch.object(
            review, "request_json",
            side_effect=[verdict(False), {"hook": bad_hook}, verdict(), {"hook": GOOD_HOOK}, verdict()],
        ):
            text = post.review_episode_post(EPISODE, compose("企画書の文章を書く。"), SPOTIFY, APPLE, {})
        self.assertEqual(text, compose(GOOD_HOOK))
        self.assertNotIn("example.com", text)

    def test_approved_cache_is_reused_only_for_same_source_and_final_text(self):
        state = {}
        draft = compose(GOOD_HOOK)
        with patch.object(review, "request_json", return_value=verdict()) as api:
            first = post.review_episode_post(EPISODE, draft, SPOTIFY, APPLE, state)
            second = post.review_episode_post(EPISODE, draft, SPOTIFY, APPLE, state)
            self.assertEqual(first, second)
            self.assertEqual(api.call_count, 1)
            changed = {**EPISODE, "description": DESCRIPTION + "内容を補足します。"}
            post.review_episode_post(changed, draft, SPOTIFY, APPLE, state)
            self.assertEqual(api.call_count, 2)
        state["post_review"]["text"] = compose("差し替えた文章。")
        with patch.object(review, "request_json") as api:
            with self.assertRaises(review.PostReviewError):
                post.review_episode_post(changed, draft, SPOTIFY, APPLE, state)
            api.assert_not_called()

    def test_failed_review_is_cached_and_explicit_force_allows_retry(self):
        state = {}
        draft = compose(GOOD_HOOK)
        with patch.object(review, "request_json", side_effect=review.PostReviewError("API unavailable")) as api:
            for _ in range(2):
                with self.assertRaises(review.PostReviewError):
                    post.review_episode_post(EPISODE, draft, SPOTIFY, APPLE, state)
            self.assertEqual(api.call_count, 1)
        with patch.dict(post.os.environ, {"FORCE_POST_REVIEW": "1"}):
            with patch.object(review, "request_json", return_value=verdict()) as api:
                post.review_episode_post(EPISODE, draft, SPOTIFY, APPLE, state)
                api.assert_called_once()

    def test_review_requires_literal_source_evidence(self):
        result = verdict()
        result["source_evidence"] = ["AIを使えば売上が2倍になる"]
        self.assertTrue(review.review_issues(result, DESCRIPTION))
        result["source_evidence"] = []
        self.assertTrue(review.review_issues(result, DESCRIPTION))

    def test_missing_checks_and_string_true_are_rejected(self):
        result = verdict()
        result["checks"].pop("faithful")
        with self.assertRaises(review.PostReviewError):
            review.review_issues(result, DESCRIPTION)
        result = verdict()
        result["checks"]["natural"]["passed"] = "true"
        with self.assertRaises(review.PostReviewError):
            review.review_issues(result, DESCRIPTION)


class APITests(unittest.TestCase):
    def setUp(self):
        self.env = patch.dict(review.os.environ, {"OPENAI_API_KEY": "test-key"}, clear=True)
        self.env.start()
        self.addCleanup(self.env.stop)

    def response(self, body: dict) -> MagicMock:
        response = MagicMock()
        response.__enter__.return_value.read.return_value = json.dumps(body).encode("utf-8")
        return response

    def test_request_uses_structured_output_and_does_not_store_response(self):
        body = {"status": "completed", "output": [{"type": "message", "content": [
            {"type": "output_text", "text": json.dumps(verdict())}
        ]}]}
        with patch.object(review, "urlopen", return_value=self.response(body)) as api:
            result = review.request_json("review", {"candidate": "公開原稿"}, review.REVIEW_SCHEMA)
        self.assertEqual(result, verdict())
        request = api.call_args.args[0]
        payload = json.loads(request.data)
        self.assertEqual(request.full_url, review.API_URL)
        self.assertFalse(payload["store"])
        self.assertTrue(payload["text"]["format"]["strict"])
        self.assertNotIn("test-key", request.data.decode())

    def test_refusal_incomplete_and_malformed_responses_stop_review(self):
        bodies = [
            {"status": "incomplete", "output": []},
            {"status": "completed", "output": [{"type": "message", "content": [{"type": "refusal"}]}]},
            {"status": "completed", "output": [{"type": "message", "content": [{"type": "output_text", "text": "invalid"}]}]},
        ]
        for body in bodies:
            with self.subTest(body=body), patch.object(review, "urlopen", return_value=self.response(body)):
                with self.assertRaises(review.PostReviewError):
                    review.request_json("review", {}, review.REVIEW_SCHEMA)

    def test_network_errors_are_not_retried_or_logged_with_response_body(self):
        errors = [
            URLError("unavailable"), TimeoutError(),
            HTTPError(review.API_URL, 401, "error", {}, io.BytesIO(b"test-key")),
        ]
        for error in errors:
            with self.subTest(error=type(error)), patch.object(review, "urlopen", side_effect=error) as api:
                with self.assertRaises(review.PostReviewError) as caught:
                    review.request_json("review", {}, review.REVIEW_SCHEMA)
                self.assertNotIn("test-key", str(caught.exception))
                api.assert_called_once()

    def test_missing_key_causes_no_network_request(self):
        with patch.dict(review.os.environ, {}, clear=True), patch.object(review, "urlopen") as api:
            with self.assertRaises(review.PostReviewError):
                review.request_json("review", {}, review.REVIEW_SCHEMA)
            api.assert_not_called()


class PostingBoundaryTests(unittest.TestCase):
    def test_already_posted_episode_needs_no_api_key_or_review(self):
        with (
            patch.dict(post.os.environ, {}, clear=True),
            patch.object(post, "load_state", return_value={"posted_guids": [EPISODE["guid"]]}),
            patch.object(post, "refresh_apple_show_cache", return_value=False),
            patch.object(post, "latest_episode", return_value=EPISODE),
            patch.object(post, "build_episode_post") as build,
            patch.object(review, "request_json") as api,
            patch.object(post, "post_to_x") as send,
            patch.object(post, "save_state") as save,
        ):
            self.assertEqual(post.main(), 0)
        build.assert_not_called()
        api.assert_not_called()
        send.assert_not_called()
        save.assert_not_called()

    def test_dry_run_reviews_copy_without_saving_state_or_posting(self):
        with (
            patch.dict(post.os.environ, {"OPENAI_API_KEY": "test-key", "DRY_RUN": "1"}, clear=True),
            patch.object(post, "load_state", return_value={"posted_guids": []}),
            patch.object(post, "refresh_apple_show_cache", return_value=False),
            patch.object(post, "_episodes_from_rss", return_value=[EPISODE]),
            patch.object(post, "build_episode_post", return_value=(compose(GOOD_HOOK), SPOTIFY, APPLE)),
            patch.object(review, "request_json", return_value=verdict()) as api,
            patch.object(post, "post_to_x") as send,
            patch.object(post, "save_state") as save,
        ):
            self.assertEqual(post.main(), 0)
        api.assert_called_once()
        send.assert_not_called()
        save.assert_not_called()

    def run_main(self, api_effect: object) -> tuple[MagicMock, MagicMock, dict]:
        state = {"posted_guids": []}
        with ExitStack() as stack:
            stack.enter_context(patch.dict(post.os.environ, {"OPENAI_API_KEY": "test-key"}, clear=True))
            stack.enter_context(patch.object(post, "load_state", return_value=state))
            stack.enter_context(patch.object(post, "refresh_apple_show_cache", return_value=False))
            stack.enter_context(patch.object(post, "latest_episode", return_value=EPISODE))
            stack.enter_context(patch.object(post, "build_episode_post", return_value=(compose(GOOD_HOOK), SPOTIFY, APPLE)))
            saved = stack.enter_context(patch.object(post, "save_state"))
            send = stack.enter_context(patch.object(post, "post_to_x", return_value={"data": {"id": "posted-id"}}))
            stack.enter_context(patch.object(review, "request_json", side_effect=api_effect))
            stack.enter_context(patch("builtins.print"))
            if isinstance(api_effect, Exception):
                with self.assertRaises(review.PostReviewError):
                    post.main()
            else:
                self.assertEqual(post.main(), 0)
        return send, saved, state

    def test_api_failure_saves_hold_without_posting_or_marking_posted(self):
        send, saved, state = self.run_main(review.PostReviewError("API unavailable"))
        send.assert_not_called()
        saved.assert_called_once()
        self.assertEqual(state["posted_guids"], [])
        self.assertNotIn("last_post", state)
        self.assertEqual(state["post_review"]["status"], "held")

    def test_only_exact_reviewed_copy_reaches_x(self):
        send, saved, state = self.run_main([verdict()])
        send.assert_called_once_with(compose(GOOD_HOOK))
        self.assertEqual(state["post_review"]["text"], send.call_args.args[0])
        self.assertIn(EPISODE["guid"], state["posted_guids"])
        self.assertEqual(saved.call_count, 2)


if __name__ == "__main__":
    unittest.main()
