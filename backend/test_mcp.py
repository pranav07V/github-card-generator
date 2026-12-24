"""Offline tests for the card pipeline and its MCP tools.

Run everything:          python -m unittest
Include the live checks: set RUN_LIVE_TESTS=1 first (uses GitHub and Gemini)
"""
import asyncio
import os
import time
import unittest
from unittest import mock

import httpx

import cards
import mcp_server
from test_support import CardTestCase, repo, user


class Usernames(unittest.TestCase):
    def test_accepted_forms(self):
        for raw, expected in {
            " torvalds ": "torvalds", "@torvalds": "torvalds", "a": "a", "a" * 39: "a" * 39,
            "https://github.com/torvalds": "torvalds", "github.com/torvalds/linux?tab=x": "torvalds",
            "HTTP://WWW.GitHub.com/Torvalds/": "Torvalds", "legacy-": "legacy-", "dev_corp": "dev_corp",
            "https://github.com/orgs/microsoft/people": "microsoft", "github.com/orgs/microsoft": "microsoft",
            "https://github.com/ORGS/microsoft?tab=x": "microsoft", "https://github.com/sponsors/torvalds": "torvalds",
            "https://github.com/orgs": "orgs", "https://github.com/orgs/": "orgs", "orgs": "orgs",
        }.items():
            with self.subTest(raw):
                self.assertEqual(cards.normalize_username(raw), expected)

    def test_rejected_forms(self):
        for raw in ("", "   ", "@", "a" * 40, "two words", "../x", "..\\x", "a/b", "a.b", "é", "x\n<b>",
                    "https://github.com/", "https://evil.com/torvalds", "%2e%2e", None):
            with self.subTest(raw), self.assertRaises(cards.CardError) as caught:
                cards.normalize_username(raw)
            self.assertEqual(caught.exception.code, "invalid_username")

    def test_filenames(self):
        self.assertEqual(cards.card_filename("Torvalds"), cards.card_filename("torvalds"))
        self.assertEqual(cards.card_filename("x", "designer"), "x.designer.html")
        self.assertEqual(cards.card_filename("CON"), "con~.html")
        with self.assertRaises(cards.CardError):
            cards.card_filename("x", "../../evil")


class Fetching(CardTestCase):
    async def error_code(self, handler):
        self.github(handler)
        with self.assertRaises(cards.CardError) as caught:
            await cards.fetch_profile("octo")
        return caught.exception.code

    async def test_expired_token_is_dropped_on_retry(self):
        os.environ["GITHUB_TOKEN"] = "expired"

        def handler(request):
            if "authorization" in request.headers:
                return httpx.Response(401)
            return httpx.Response(200, json=[] if request.url.path.endswith("/repos") else user())
        self.github(handler)
        self.assertEqual((await cards.fetch_profile("octo"))["login"], "Octo")
        self.assertEqual(["authorization" in r.headers for r in self.requests], [True, False, False])

    async def test_placeholder_token_is_not_sent(self):
        os.environ["GITHUB_TOKEN"] = "your_github_token_here"
        self.github_profile()
        await cards.fetch_profile("octo")
        self.assertFalse(any("authorization" in r.headers for r in self.requests))

    async def test_errors_are_classified(self):
        def fail(request):
            raise httpx.ConnectTimeout("slow")

        def offline(request):
            raise httpx.ConnectError("offline")
        for expected, handler in [
            ("not_found", lambda r: httpx.Response(404)),
            ("rate_limited", lambda r: httpx.Response(429)),
            ("rate_limited", lambda r: httpx.Response(403, headers={"x-ratelimit-remaining": "0"})),
            ("rate_limited", lambda r: httpx.Response(403, json={"message": "secondary rate limit"})),
            ("upstream", lambda r: httpx.Response(403)),
            ("upstream", lambda r: httpx.Response(500)),
            ("upstream", lambda r: httpx.Response(200, text="<html>not json")),
            ("upstream", lambda r: httpx.Response(200, json=[])),
            ("upstream", fail),
            ("upstream", offline),
        ]:
            with self.subTest(expected):
                self.assertEqual(await self.error_code(handler), expected)

    async def test_rate_limit_says_when_to_retry(self):
        reset = str(int(time.time()) + 600)
        self.github(lambda r: httpx.Response(403, headers={"x-ratelimit-remaining": "0", "x-ratelimit-reset": reset}))
        with self.assertRaisesRegex(cards.CardError, "10 minutes"):
            await cards.fetch_profile("octo")

    async def test_failed_repo_request_is_not_shown_as_no_repos(self):
        self.assertEqual(await self.error_code(
            lambda r: httpx.Response(502) if r.url.path.endswith("/repos") else httpx.Response(200, json=user())), "upstream")

    async def test_most_starred_repo_is_found_beyond_the_first_page(self):
        repos = [repo(name=f"r{i}", stargazers_count=0) for i in range(149)] + [repo(name="old-hit", stargazers_count=9000)]
        self.github_profile(user(public_repos=150), repos)
        self.assertEqual((await cards.fetch_profile("octo"))["top_repos"][0]["name"], "old-hit")

    async def test_repo_requests_are_capped(self):
        self.github_profile(user(public_repos=50000), [])
        await cards.fetch_profile("octo")
        self.assertEqual(len(self.requests), 1 + cards.MAX_REPO_PAGES + 1)  # and one search

    def big_account(self):
        busy = [repo(name=f"r{i}", stargazers_count=10) for i in range(500)]
        return user(public_repos=501), busy + [repo(name="flagship", stargazers_count=900)]

    async def test_most_starred_repo_is_found_beyond_the_repo_cap(self):
        self.github_profile(*self.big_account())
        data = await cards.fetch_profile("octo")
        self.assertEqual(data["top_repos"][0]["name"], "flagship")
        self.assertEqual(cards.analyze(data)["fun_fact"], "Most-starred project: 'flagship' with 900 stars.")
        query = self.requests[-1].url.params
        self.assertEqual((query["q"], query["sort"]), ("user:octo is:public", "stars"))

    async def test_no_most_starred_claim_when_the_search_fails(self):
        profile, repos = self.big_account()

        def offline(request):
            raise httpx.ConnectError("offline")
        for search in (lambda r: httpx.Response(403, headers={"x-ratelimit-remaining": "0"}),
                       lambda r: httpx.Response(422), lambda r: httpx.Response(200, json={"items": []}), offline):
            def handler(request):
                if request.url.path == "/search/repositories":
                    return search(request)
                if request.url.path.endswith("/repos"):
                    page = int(request.url.params["page"])
                    return httpx.Response(200, json=repos[(page - 1) * 100:page * 100])
                return httpx.Response(200, json=profile)
            self.github(handler)
            data = await cards.fetch_profile("octo")
            self.assertEqual(data["top_repos"][0]["name"], "r0")
            self.assertEqual(cards.analyze(data)["fun_fact"], "Popular project: 'r0' with 10 stars.")

    async def test_no_repos_makes_no_repo_request(self):
        self.github_profile(user(public_repos=0), [])
        data = await cards.fetch_profile("octo")
        self.assertEqual((data["top_repos"], len(self.requests)), ([], 1))

    async def test_forks_are_only_used_as_a_last_resort(self):
        fork = repo(name="fork", fork=True, language="C", stargazers_count=99)
        self.github_profile(user(public_repos=2), [fork, repo(name="mine")])
        data = await cards.fetch_profile("octo")
        self.assertEqual([r["name"] for r in data["top_repos"]], ["mine"])
        self.assertEqual(data["most_used_languages"], ["Python"])

        self.github_profile(user(), [fork])
        self.assertEqual((await cards.fetch_profile("octo"))["top_repos"][0]["name"], "fork")

    async def test_null_fields(self):
        self.github_profile(user(name=None, bio=None, avatar_url=None, followers=None, created_at=None),
                            [repo(description=None, language=None, stargazers_count=None)])
        data = await cards.fetch_profile("octo")
        html = cards.render_card("octo", data, cards.analyze(data))
        self.assertEqual(data["name"], "Octo")
        self.assertNotIn("None", html)


class SharedAllowance(CardTestCase):
    """GitHub allows 60 requests an hour without a token, shared by everyone using the app."""

    async def test_switching_themes_does_not_ask_github_again(self):
        self.github_profile()
        for theme in (None, *cards.THEMES):
            await cards.create_card("octo", theme)
        await cards.create_card("OCTO")
        self.assertEqual(len(self.requests), 2)  # the profile and one page of repos

    async def test_simultaneous_requests_share_one_lookup(self):
        self.github_profile()
        await asyncio.gather(*(cards.create_card("octo") for _ in range(8)))
        self.assertEqual(len(self.requests), 2)

    async def test_people_waiting_for_the_same_name_fail_together(self):
        async def stall(request):
            await asyncio.sleep(0.05)
            raise httpx.ReadTimeout("slow")
        self.github(stall)
        results = await asyncio.gather(*(cards.create_card("octo") for _ in range(8)), return_exceptions=True)
        self.assertEqual({type(r) for r in results}, {cards.CardError})
        self.assertEqual(len(self.requests), 1)  # not one after another

    async def test_one_person_giving_up_does_not_stop_the_others(self):
        async def slow(request):
            await asyncio.sleep(0.1)
            return httpx.Response(200, json=[] if request.url.path.endswith("/repos") else user())
        self.github(slow)
        first, second = (asyncio.create_task(cards.create_card("octo")) for _ in range(2))
        await asyncio.sleep(0.05)
        first.cancel()
        self.assertEqual((await second)["username"], "Octo")

    async def test_links_to_missing_accounts_do_not_keep_asking_github(self):
        self.github(lambda r: httpx.Response(404))
        for _ in range(5):
            with self.assertRaises(cards.CardError) as caught:
                await cards.create_card("ghost")
            self.assertEqual(caught.exception.code, "not_found")
        self.assertEqual(len(self.requests), 1)

    async def test_result_says_what_it_cost(self):
        self.github_profile(user(public_repos=501), [repo(name=f"r{i}") for i in range(501)])
        costs = [(await cards.create_card("octo", theme))["github_requests"] for theme in (None, "hacker")]
        self.assertEqual(costs, [cards.MAX_REQUESTS_PER_PROFILE, 0])
        self.assertEqual(len(self.requests), cards.MAX_REQUESTS_PER_PROFILE)

    async def test_old_profiles_are_fetched_again(self):
        self.github_profile()
        with mock.patch.object(cards, "PROFILE_TTL", 0):
            await cards.create_card("octo")
            await cards.create_card("octo")
        self.assertEqual(len(self.requests), 4)

    async def test_failures_are_not_remembered(self):
        self.github(lambda r: httpx.Response(500))
        with self.assertRaises(cards.CardError):
            await cards.create_card("octo")
        self.github_profile()
        self.assertEqual((await cards.create_card("octo"))["username"], "Octo")

    async def test_remembered_profiles_are_capped(self):
        self.github_profile()
        with mock.patch.object(cards, "MAX_PROFILES", 3):
            for i in range(5):
                await cards.create_card(f"user{i}")
        self.assertEqual(list(cards._profiles), ["user2", "user3", "user4"])


class Analysis(unittest.TestCase):
    def test_skills_are_never_invented(self):
        self.assertEqual(cards.analyze({})["top_skills"], [])

    def test_theme_follows_the_most_used_language(self):
        for languages, extra, expected in [
            (["Python", "Go", "Java", "C"], {}, "builder"), (["C"], {}, "hacker"), (["HTML", "C"], {}, "designer"),
            (["Jupyter Notebook"], {}, "researcher"), (["Go"], {"followers": 501}, "open-source-hero"),
        ]:
            with self.subTest(languages):
                self.assertEqual(cards.analyze({"most_used_languages": languages, **extra})["card_theme"], expected)

    def test_malformed_tool_input_does_not_crash(self):
        bad = {"most_used_languages": [None, 3, "Go"], "top_repos": [None, {}, "x"], "followers": "many", "public_repos": None, "bio": 7}
        self.assertIn("Untitled", cards.render_card("x", bad, cards.analyze(bad)))
        self.assertTrue(cards.render_card("x", {}, {}))

    def test_own_bio_always_comes_first(self):
        for extra in ({}, {"followers": 5000}, {"public_repos": 40, "own_repos": 40}, {"type": "Organization"},
                      {"own_repos": 0, "top_repos": [{"name": "fork"}]}):
            with self.subTest(extra):
                self.assertEqual(cards.analyze({"bio": "My own words", **extra})["developer_vibe"], "My own words")

    def test_claims_match_the_data(self):
        for data, expected in [
            ({"followers": 5000, "most_used_languages": ["C"]}, "A C developer with 5,000 people following their work."),
            ({"followers": 5000}, "A developer with 5,000 people following their work."),
            ({"public_repos": 90, "own_repos": 31}, "A builder with 31 public repos of their own and counting."),
            ({"public_repos": 900, "own_repos": 400, "top_repos_complete": True}, "A builder with 400+ public repos of their own and counting."),
            ({"public_repos": 40, "own_repos": 2, "most_used_languages": ["Go"]}, "A focused Go developer crafting solutions one commit at a time."),
            ({"created_at": "2011-01-25T18:44:36Z"}, "On GitHub since 2011."),
            ({}, "A GitHub user."),
        ]:
            with self.subTest(data):
                self.assertEqual(cards.analyze(data)["developer_vibe"], expected)

    def test_long_bio_is_shortened_at_a_word(self):
        vibe = cards.analyze({"bio": "word " * 60})["developer_vibe"]
        self.assertLessEqual(len(vibe), 121)
        self.assertTrue(vibe.endswith("word…"))
        self.assertLessEqual(len(cards.analyze({"bio": "x" * 500})["developer_vibe"]), 121)

    def test_singular_star(self):
        self.assertTrue(cards.analyze({"top_repos": [{"name": "a", "stars": 1}]})["fun_fact"].endswith("1 star."))


class ForksOnly(CardTestCase):
    async def test_copies_of_other_projects_are_not_called_their_work(self):
        self.github_profile(user(public_repos=40), [repo(name=f"fork{i}", fork=True, language="C") for i in range(40)])
        data = await cards.fetch_profile("octo")
        analysis = cards.analyze(data)
        self.assertEqual(data["own_repos"], 0)
        self.assertEqual(analysis["developer_vibe"], "Exploring other people's projects on GitHub.")
        self.assertEqual(analysis["fun_fact"], "Has a copy of 'fork0'.")


    async def test_own_famous_repo_among_many_forks_is_not_called_a_copy(self):
        forks = [repo(name=f"fork{i}", fork=True, language="C") for i in range(500)]
        famous = repo(name="famous", stargazers_count=90000, language="Rust")
        self.github_profile(user(public_repos=501), [*forks, famous])
        data = await cards.fetch_profile("octo")
        analysis = cards.analyze(data)
        self.assertEqual(analysis["fun_fact"], "Their repo 'famous' has 90,000 stars — serious street cred.")
        self.assertEqual(analysis["developer_vibe"], "A focused Rust developer crafting solutions one commit at a time.")

    def test_languages_of_forks_are_not_called_their_own(self):
        forks = {"own_repos": 0, "top_repos": [{"name": "fork"}], "most_used_languages": ["C"]}
        self.assertEqual(cards.analyze({**forks, "type": "Organization"})["developer_vibe"], "An organization building in the open.")
        self.assertEqual(cards.analyze({**forks, "followers": 5000})["developer_vibe"],
                         "A developer with 5,000 people following their work.")


class Rendering(CardTestCase):
    def test_untrusted_text_is_escaped(self):
        evil = '"><script>alert(1)</script>'
        html = cards.render_card("x", {
            "name": evil, "login": evil, "location": evil, "avatar_url": 'https://a/" onerror="alert(1)',
            "top_repos": [{"name": evil, "description": evil, "stars": evil}],
        }, {"developer_vibe": evil, "fun_fact": evil, "top_skills": [evil], "card_theme": evil})
        self.assertNotIn("<script", html)
        self.assertNotIn('" onerror=', html)

    def test_only_https_avatars(self):
        for url in ("javascript:alert(1)", "http://a/b.png", None, 5):
            self.assertNotIn("<img", cards.render_card("x", {"avatar_url": url}, {}))

    def test_theme_text_is_readable(self):
        def luminance(color):
            channels = [int(color[i:i + 2], 16) / 255 for i in (1, 3, 5)]
            r, g, b = [c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4 for c in channels]
            return 0.2126 * r + 0.7152 * g + 0.0722 * b

        for name, t in cards.THEMES.items():
            for fg, bg in [("text", "bg"), ("muted", "bg"), ("accent", "bg"), ("on_accent", "accent")]:
                with self.subTest(theme=name, pair=(fg, bg)):
                    dark, light = sorted((luminance(t[fg]), luminance(t[bg])))
                    self.assertGreaterEqual((light + 0.05) / (dark + 0.05), 4.5)

    def test_saved_file_is_a_complete_document(self):
        self.assertEqual(cards.save_card_html("Octo", "<p>★ é \ud800</p>"), "/static/cards/octo.html")
        with open(os.path.join(self.cards_dir, "octo.html"), encoding="utf-8") as f:
            saved = f.read()
        self.assertIn('<meta charset="utf-8">', saved)
        self.assertIn("★ é", saved)
        self.assertEqual(os.listdir(self.cards_dir), ["octo.html"])

    def test_full_documents_are_not_wrapped_twice(self):
        cards.save_card_html("octo", "\n<!DOCTYPE html><html></html>")
        with open(os.path.join(self.cards_dir, "octo.html"), encoding="utf-8") as f:
            self.assertEqual(f.read().lower().count("<html"), 1)

    def test_locked_file_is_retried_and_leaves_no_temp_file(self):
        real, calls = os.replace, []

        def flaky(src, dst):
            calls.append(src)
            if len(calls) < 3:
                raise PermissionError
            real(src, dst)
        with mock.patch.object(cards.os, "replace", flaky):
            cards.save_card_html("octo", "x")
        with mock.patch.object(cards.os, "replace", side_effect=PermissionError), self.assertRaises(PermissionError):
            cards.save_card_html("other", "x")
        self.assertEqual(os.listdir(self.cards_dir), ["octo.html"])


class Tools(CardTestCase):
    async def test_step_by_step_tools(self):
        self.github_profile()
        data = await mcp_server.scrape_github("octo")
        analysis = await mcp_server.analyze_profile(data)
        html = await mcp_server.generate_card_html("octo", data, analysis)
        self.assertIn("Octo Cat", html)
        self.assertEqual(await mcp_server.save_card("octo", html), "/static/cards/octo.html")

    async def test_save_card_cannot_leave_the_cards_folder(self):
        for name in ("../../main", "..\\..\\main", "/etc/x"):
            with self.subTest(name), self.assertRaises(cards.CardError):
                await mcp_server.save_card(name, "x")
        self.assertEqual(os.listdir(self.cards_dir), [])

    async def test_create_dev_card(self):
        self.github_profile()
        self.assertEqual(await mcp_server.create_dev_card("octo", "designer"),
                         {"username": "Octo", "card_url": "/static/cards/octo.designer.html", "theme": "designer",
                          "github_requests": 2})
        self.github(lambda r: httpx.Response(404))
        self.assertEqual((await mcp_server.create_dev_card("ghost"))["code"], "not_found")


@unittest.skipUnless(os.getenv("RUN_LIVE_TESTS") == "1", "set RUN_LIVE_TESTS=1 to use the network")
class LiveGitHub(CardTestCase):
    async def test_end_to_end(self):
        os.environ.pop("GITHUB_TOKEN", None)
        result = await mcp_server.create_dev_card("torvalds")
        self.assertEqual(result.get("card_url"), "/static/cards/torvalds.html", result)


if __name__ == "__main__":
    unittest.main()
