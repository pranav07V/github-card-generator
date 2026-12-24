"""Offline tests for the HTTP API and how it falls back when the agent fails."""
import asyncio
import json
import os
import re
import runpy
import time
import unittest
from unittest import mock

import httpx
from fastapi import FastAPI
from fastapi.testclient import TestClient

import cards
import main
from test_support import CardTestCase, repo, user

REAL_LIMIT = main.VISITOR_LIMIT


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

    def test_health_shows_whether_the_agent_works(self):
        self.github_profile()

        def health():
            return self.client.get("/health").json()
        self.assertEqual(health(), {"status": "healthy", "agent": "ready"})
        self.agent.side_effect = RuntimeError("model not found")
        self.generate(username="octo")
        self.assertEqual(health(), {"status": "healthy", "agent": "paused"})
        with mock.patch.object(main.config, "gemini_configured", lambda: False):
            self.assertEqual(health(), {"status": "healthy", "agent": "off"})

    def test_works_without_a_gemini_key(self):
        self.github_profile()
        with mock.patch.object(main.config, "gemini_configured", lambda: False):
            self.assertEqual(self.generate(username="octo", theme="hacker").json()["theme"], "hacker")
        self.agent.assert_not_awaited()

    def test_error_statuses(self):
        for code, status in {"rate_limited": 429, "upstream": 502}.items():
            with self.subTest(code):
                self.agent.return_value = {"error": "message", "code": code}
                response = self.generate(username="octo")
                self.assertEqual((response.status_code, response.json()["detail"]), (status, "message"))

    def test_not_found_from_the_agent_is_checked_directly(self):
        """The model may have changed the name, so its "not found" can be about someone else."""
        self.agent.return_value = {"error": "No GitHub user named “octoo” was found.", "code": "not_found"}
        self.github_profile()
        self.assertEqual(self.generate(username="octo").json()["card_url"], "/static/cards/octo.html")
        self.github(lambda r: httpx.Response(404))
        response = self.generate(username="ghost")
        self.assertEqual((response.status_code, response.json()["detail"]), (404, "No GitHub user named “ghost” was found."))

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


class VisitorLimit(ApiTestCase):
    def setUp(self):
        super().setUp()
        self.patch(mock.patch.dict(main._visits, clear=True))
        self.patch(mock.patch.object(main, "TRUSTED_PROXIES", 0))
        # Each card here costs one GitHub request... and room for a full one must be left.
        self.github_profile(user(public_repos=0), [])
        self.patch(mock.patch.object(main, "VISITOR_LIMIT", cards.MAX_REQUESTS_PER_PROFILE + 1))
        self.patch(mock.patch.object(main, "VISITOR_LIMIT_WITH_TOKEN", cards.MAX_REQUESTS_PER_PROFILE + 3))

    def visit(self, address, forwarded=None, username="octo"):
        client = TestClient(main.app, client=(address, 1))
        headers = {"X-Forwarded-For": forwarded} if forwarded else {}
        return client.post("/generate", json={"username": username}, headers=headers)

    def statuses(self, count, *args, **kwargs):
        return [self.visit(*args, **kwargs).status_code for _ in range(count)]

    def test_one_visitor_cannot_use_up_the_allowance(self):
        self.assertEqual(self.statuses(3, "8.8.8.8"), [200, 200, 429])
        self.assertIn("60 minutes", self.visit("8.8.8.8").json()["detail"])
        self.assertEqual(self.visit("8.8.4.4").status_code, 200)

    def test_limit_is_higher_with_a_token_and_ends_after_an_hour(self):
        with mock.patch.dict("os.environ", {"GITHUB_TOKEN": "t"}):
            self.assertEqual(self.statuses(5, "8.8.8.8"), [200] * 4 + [429])
        with mock.patch.object(main.time, "monotonic", return_value=time.monotonic() + 3601):
            self.assertEqual(self.visit("8.8.8.8").status_code, 200)

    def test_big_accounts_cannot_use_up_the_allowance_either(self):
        self.github_profile(user(public_repos=600), [repo(name=f"r{i}") for i in range(500)])
        self.patch(mock.patch.object(main, "VISITOR_LIMIT", REAL_LIMIT))
        codes = [self.visit("8.8.8.8", username=f"big{i}").status_code for i in range(12)]
        self.assertIn(429, codes)
        self.assertLessEqual(len(self.requests), 50)

    def test_twenty_ordinary_cards_are_allowed(self):
        self.github_profile()
        self.patch(mock.patch.object(main, "VISITOR_LIMIT", REAL_LIMIT))
        codes = [self.visit("8.8.8.8", username=f"user{i}").status_code for i in range(21)]
        self.assertEqual(codes, [200] * 20 + [429])

    def test_cost_reported_by_the_agent_counts(self):
        self.agent.return_value = {"username": "Octo", "card_url": "/static/cards/octo.html", "theme": "builder",
                                   "github_requests": 7}
        self.assertEqual(self.statuses(2, "8.8.8.8"), [200, 429])
        self.assertNotIn("github_requests", self.visit("8.8.4.4").json())

    def test_checking_the_agents_answer_again_is_charged_too(self):
        self.github(lambda r: httpx.Response(404))
        self.patch(mock.patch.object(main, "VISITOR_LIMIT", REAL_LIMIT))
        self.agent.return_value = {"error": "not found", "code": "not_found"}  # one request, in the agent's process
        codes = [self.visit("8.8.8.8", username=f"ghost{i}").status_code for i in range(30)]
        self.assertIn(429, codes)
        self.assertLessEqual(self.agent.await_count + len(self.requests), 50)

    def test_a_card_for_someone_else_is_charged_too(self):
        self.agent.return_value = {"username": "x", "card_url": "/static/cards/x.html", "theme": "builder", "github_requests": 6}
        self.visit("8.8.8.8")
        self.assertEqual([cost for _, cost in main._visits["8.8.8.8"]], [7])

    def test_old_visitors_are_forgotten(self):
        self.visit("8.8.8.8")
        with mock.patch.object(main.time, "monotonic", return_value=time.monotonic() + 3601):
            self.visit("8.8.4.4")
        self.assertEqual(list(main._visits), ["8.8.4.4"])

    def test_typing_mistakes_are_free(self):
        self.assertEqual({self.visit("8.8.8.8", username="not valid").status_code for _ in range(5)}, {400})
        self.assertEqual(self.visit("8.8.8.8").status_code, 200)

    def test_visitors_are_not_limited_together_when_they_look_the_same(self):
        for address in ("127.0.0.1", "192.168.1.5", "169.254.169.126", "testclient"):
            with self.subTest(address):
                self.assertEqual(self.statuses(4, address), [200] * 4)
        self.assertEqual(self.statuses(4, "172.18.0.3", "8.8.8.8"), [200] * 4)  # a proxy we were not told about

    def test_visitor_behind_known_proxies(self):
        with mock.patch.object(main, "TRUSTED_PROXIES", 1):
            self.assertEqual(self.statuses(3, "172.18.0.3", "8.8.8.8"), [200, 200, 429])
            self.assertEqual(self.visit("172.18.0.3", "1.1.1.1, 8.8.8.8").status_code, 429)  # made-up first entry
            self.assertEqual(self.visit("172.18.0.3", "8.8.4.4").status_code, 200)
        with mock.patch.object(main, "TRUSTED_PROXIES", 3):
            self.assertEqual(self.visit("169.254.1.1", "8.8.8.8, 169.254.1.1, 34.1.1.1").status_code, 429)

    def test_a_missing_header_does_not_lift_the_limit(self):
        with mock.patch.object(main, "TRUSTED_PROXIES", 1):
            self.assertEqual(self.statuses(3, "8.8.8.8"), [200, 200, 429])

    def test_ipv4_written_as_ipv6_is_still_one_visitor_each(self):
        self.assertEqual(self.statuses(3, "::ffff:8.8.8.8"), [200, 200, 429])
        self.assertEqual(self.visit("::ffff:8.8.4.4").status_code, 200)

    def test_one_ipv6_household_is_one_visitor(self):
        codes = [self.visit(f"2001:4860:4860::{i}").status_code for i in (1, 2, 3)]
        self.assertEqual(codes, [200, 200, 429])

    def test_rebuilding_shared_cards_counts_but_opening_saved_ones_does_not(self):
        client = TestClient(main.app, client=("8.8.8.8", 1))
        codes = [client.get(f"/card/user{i}").status_code for i in range(3)]
        self.assertEqual(codes, [200, 200, 429])
        self.assertEqual({client.get("/card/user0").status_code for _ in range(5)}, {200})


class Startup(unittest.TestCase):
    def test_local_run_is_only_open_to_this_computer(self):
        for host, expected in ((None, "127.0.0.1"), ("", "127.0.0.1"), ("0.0.0.0", "0.0.0.0")):
            with self.subTest(host), mock.patch.dict("os.environ"), mock.patch("uvicorn.run") as run:
                os.environ.pop("HOST", None)
                if host is not None:
                    os.environ["HOST"] = host
                runpy.run_path(main.__file__, run_name="__main__")
                self.assertEqual(run.call_args.kwargs["host"], expected)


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

    def test_link_checkers_get_an_answer_for_a_lost_card(self):
        self.github_profile()
        response = self.static_files().head("/static/cards/octo.html")
        self.assertEqual((response.status_code, response.text), (200, ""))

    def test_link_that_cannot_be_rebuilt_explains_why(self):
        self.github(lambda r: httpx.Response(404))
        response = self.static_files().get("/static/cards/ghost.html")
        self.assertEqual(response.status_code, 404)
        self.assertIn("text/html", response.headers["content-type"])
        self.assertRegex(response.text, r'<p class="problem"[^>]*>No GitHub user named')  # app.js shows this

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
