"""GPT-5 models on api.openai.com refuse "max_tokens" with a 400, so every
request from Fantoma failed (found 2026-12-12 setting up a gpt-5.4-mini run)."""
from unittest import mock

from fantoma.llm.client import LLMClient


def _sent(base_url):
    resp = mock.Mock(status_code=200)
    resp.json.return_value = {"choices": [{"message": {"content": "OK"}}]}
    with mock.patch("fantoma.llm.client.httpx.post", return_value=resp) as post:
        LLMClient(base_url, api_key="k", model="m").chat([{"role": "user", "content": "hi"}], max_tokens=77)
    return post.call_args.kwargs["json"]


def test_openai_gets_max_completion_tokens():
    p = _sent("https://api.openai.com/v1")
    assert p["max_completion_tokens"] == 77 and "max_tokens" not in p


def test_other_endpoints_keep_max_tokens():
    p = _sent("http://127.0.0.1:8080/v1")
    assert p["max_tokens"] == 77 and "max_completion_tokens" not in p
