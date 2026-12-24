"""Shared fixtures: a fake GitHub and a throwaway cards folder."""
import tempfile
import unittest
from unittest import mock

import httpx

import cards

RealAsyncClient = httpx.AsyncClient


def user(**overrides):
    return {"login": "Octo", "name": "Octo Cat", "type": "User", "bio": "", "location": None,
            "avatar_url": "https://avatars.githubusercontent.com/u/1", "created_at": "2011-01-25T18:44:36Z",
            "public_repos": 1, "followers": 3, **overrides}


def repo(**overrides):
    return {"name": "hello", "stargazers_count": 5, "language": "Python",
            "description": "Says hello", "fork": False, **overrides}


class CardTestCase(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.cards_dir = folder.name
        self.patch(mock.patch.object(cards, "CARDS_DIR", folder.name))
        self.patch(mock.patch.dict("os.environ", {"GITHUB_TOKEN": ""}))
        self.patch(mock.patch.dict(cards._profiles, clear=True))
        self.patch(mock.patch.dict(cards._lookups, clear=True))
        self.requests = []

    def patch(self, patcher):
        self.addCleanup(patcher.stop)
        return patcher.start()

    def github(self, handler):
        """Route GitHub calls to handler(request) instead of the network."""
        def record(request):
            self.requests.append(request)
            return handler(request)

        self.patch(mock.patch.object(
            cards.httpx, "AsyncClient",
            lambda **kw: RealAsyncClient(transport=httpx.MockTransport(record), **kw)))

    def github_profile(self, profile=None, repos=None):
        profile = profile or user()
        repos = [repo()] if repos is None else repos

        def handler(request):
            if request.url.path == "/search/repositories":
                own = [r for r in repos if not r["fork"]]
                return httpx.Response(200, json={"items": sorted(own, key=lambda r: -(r["stargazers_count"] or 0))[:6]})
            if request.url.path.endswith("/repos"):
                page = int(request.url.params["page"])
                return httpx.Response(200, json=repos[(page - 1) * 100:page * 100])
            return httpx.Response(200, json=profile)
        self.github(handler)
