"""Offline tests for the HTTP API and how it falls back when the agent fails."""
import asyncio
import json
import os
import re
import unittest
from unittest import mock

import httpx
from fastapi import FastAPI
from fastapi.testclient import TestClient

import cards
import main
from test_support import CardTestCase


class ApiTestCase(CardTestCase):
    def setUp(self):
        super().setUp()
        self.client = TestClient(main.app)
        self.patch(mock.patch.object(main, "_agent_paused_until", 0.0))
        self.patch(mock.patch.object(main.config, "gemini_configured", lambda: True))
        self.agent = self.patch(mock.patch.object(main, "ask_agent", mock.AsyncMock(return_value=None)))

    def generate(self, **body):
        return self.client.post("/generate", json=body)


class Generate(ApiTestCase):
    def test_agent_result_is_returned(self):
        result = {"username": "Octo", "card_url": "/static/cards/octo.html", "theme": "builder"}
        self.agent.return_value = result
        self.assertEqual(self.generate(username=" @Octo ").json(), result)
        self.agent.assert_awaited_once_with("Octo", "auto")

    def test_falls_back_when_the_agent_does_not_deliver(self):
        self.github_profile()
        for outcome in (None, RuntimeError("quota"), asyncio.TimeoutError(),
                        {"username": "x", "card_url": "/static/cards/someone-else.html", "theme": "builder"},
                        {"error": "bad name", "code": "invalid_username"}):
            with self.subTest(outcome):
                main._agent_paused_until = 0.0
                self.agent.side_effect = outcome if isinstance(outcome, Exception) else None
                self.agent.return_value = outcome
                response = self.generate(username="octo")
                self.assertEqual((response.status_code, response.json()["card_url"]), (200, "/static/cards/octo.html"))

    def test_failing_agent_is_not_retried_on_every_request(self):
        self.github_profile()
        self.agent.side_effect = RuntimeError("quota")
        self.generate(username="octo")
        self.generate(username="octo")
        self.assertEqual(self.agent.await_count, 1)

    def test_works_without_a_gemini_key(self):
        self.github_profile()
        with mock.patch.object(main.config, "gemini_configured", lambda: False):
            self.assertEqual(self.generate(username="octo", theme="hacker").json()["theme"], "hacker")
        self.agent.assert_not_awaited()

    def test_error_statuses(self):
        for code, status in {"not_found": 404, "rate_limited": 429, "upstream": 502}.items():
            with self.subTest(code):
                self.agent.return_value = {"error": "message", "code": code}
                response = self.generate(username="octo")
                self.assertEqual((response.status_code, response.json()["detail"]), (status, "message"))

    def test_bad_requests(self):
        for body, status in [({"username": "  "}, 400), ({"username": "../x"}, 400), ({"username": "x", "theme": "nope"}, 400),
                             ({}, 422), ({"username": None}, 422), ({"username": "x" * 201}, 422)]:
            with self.subTest(body):
                self.assertEqual(self.generate(**body).status_code, status)
        self.agent.assert_not_awaited()

    def test_internal_errors_are_not_leaked(self):
        with mock.patch.object(main.cards, "create_card", side_effect=OSError("C:/secret/path")):
            response = self.generate(username="octo")
        self.assertEqual(response.status_code, 500)
        self.assertNotIn("secret", response.text)

    def test_a_user_called_error_works(self):
        self.github_profile()
        self.assertEqual(self.generate(username="error").status_code, 200)


class ToolResults(unittest.TestCase):
    def test_known_envelopes(self):
        card = {"username": "x", "card_url": "/static/cards/x.html", "theme": "builder"}
        for response in (card, {"result": card}, {"structuredContent": card}, {"structuredContent": {"result": card}},
                         {"content": [{"type": "text", "text": json.dumps(card)}]}):
            self.assertEqual(main.parse_tool_result(response), card)

    def test_unusable_responses(self):
        for response in (None, "text", {}, {"isError": True, "content": []}, {"error": "tool crashed"},
                         {"content": [{"type": "image"}, None, {"text": "not json"}]}):
            self.assertIsNone(main.parse_tool_result(response))


class Files(ApiTestCase):
    def test_get_card(self):
        self.github(lambda r: httpx.Response(404))
        cards.save_card_html("octo", "hello")
        self.assertIn("hello", self.client.get("/card/OCTO").text)
        for path in ("/card/nobody", "/card/octo?theme=designer", "/card/octo?theme=bad", "/card/..%5C..%5Cmain", "/card/..%2F..%2Fmain"):
            self.assertEqual(self.client.get(path).status_code, 404, path)

    def static_files(self):
        """The /static mount, pointed at the throwaway cards folder."""
        cards.CARDS_DIR = os.path.join(self.cards_dir, "cards")
        app = FastAPI()
        app.mount("/static", main.CardFiles(directory=self.cards_dir))
        return TestClient(app)

    def test_shared_link_survives_losing_the_saved_file(self):
        self.github_profile()
        for url, theme in (("/static/cards/octo.html", "builder"), ("/static/cards/octo.designer.html", "designer")):
            with self.subTest(url):
                response = self.static_files().get(url)
                self.assertEqual(response.status_code, 200)
                self.assertIn("Octo Cat", response.text)
                self.assertIn(cards.THEMES[theme]["accent"], response.text)
                self.assertEqual(response.headers["content-security-policy"], cards.CARD_CSP)
        self.assertIn("Octo Cat", self.client.get("/card/octo?theme=hacker").text)

    def test_link_that_cannot_be_rebuilt_explains_why(self):
        self.github(lambda r: httpx.Response(404))
        response = self.static_files().get("/static/cards/ghost.html")
        self.assertEqual(response.status_code, 404)
        self.assertIn("text/html", response.headers["content-type"])
        self.assertIn("No GitHub user named", response.text)

    def test_only_card_names_are_rebuilt(self):
        self.github_profile()
        for url in ("cards/octo.txt", "cards/octo.auto.html", "cards/octo.nope.html", "cards/a.b.c.html", "other/octo.html"):
            with self.subTest(url):
                self.assertEqual(self.static_files().get(f"/static/{url}").status_code, 404)
        self.assertEqual(self.requests, [])

    def test_cards_cannot_run_scripts_or_go_stale(self):
        cards.save_card_html("octo", "hello")
        response = self.client.get("/card/octo")
        self.assertIn("default-src 'none'", response.headers["content-security-policy"])
        self.assertNotIn("allow-scripts", response.headers["content-security-policy"])
        self.assertEqual(response.headers["cache-control"], "no-cache")

    def test_static_mount_sends_card_headers(self):
        cards.save_card_html("octo", "hello")
        response = TestClient(main.CardFiles(directory=self.cards_dir)).get("/octo.html")
        self.assertEqual((response.status_code, response.headers["content-security-policy"]), (200, cards.CARD_CSP))

    def test_other_sites_get_no_cors_access_by_default(self):
        response = self.client.get("/health", headers={"Origin": "https://evil.example"})
        self.assertNotIn("access-control-allow-origin", response.headers)

    def test_frontend_is_served_and_offers_every_theme(self):
        page = self.client.get("/").text
        self.assertEqual(set(re.findall(r'name="theme" value="([^"]+)"', page)), {"auto", *cards.THEMES})
        for asset in ("/styles.css", "/app.js"):
            self.assertIn(asset, page)
            self.assertEqual(self.client.get(asset).status_code, 200)


if __name__ == "__main__":
    unittest.main()
