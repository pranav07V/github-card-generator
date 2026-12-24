"""Agent setup tests, plus an opt-in live run (RUN_LIVE_TESTS=1 uses Gemini quota)."""
import contextlib
import io
import os
import unittest
from types import SimpleNamespace
from unittest import mock

import cards
import check_models
import config
import main
from agent import github_card_agent, mcp_toolset


class AgentSetup(unittest.IsolatedAsyncioTestCase):
    async def test_agent_only_sees_the_one_step_tool(self):
        """Starts the real MCP server subprocess; no network needed."""
        try:
            tools = await mcp_toolset.get_tools()
        finally:
            await mcp_toolset.close()
        self.assertEqual([t.name for t in tools], ["create_dev_card"])
        self.assertEqual(github_card_agent.name, "github_card_agent")


class CheckModels(unittest.TestCase):
    def run_check(self, error=None):
        client = mock.Mock()
        client.models.list.return_value = [SimpleNamespace(name="models/gemini-2.5-flash")]
        client.models.generate_content.side_effect = error
        with mock.patch.dict("os.environ", {"GOOGLE_API_KEY": "x", "GEMINI_MODEL": ""}), \
                mock.patch.object(check_models.genai, "Client", return_value=client), \
                contextlib.redirect_stdout(io.StringIO()) as output:
            return check_models.main(), output.getvalue()

    def test_working_model_passes(self):
        self.assertEqual(self.run_check()[0], 0)

    def test_model_that_is_listed_but_does_not_answer_fails(self):
        code, output = self.run_check(RuntimeError("404 no longer available"))
        self.assertEqual(code, 1)
        self.assertIn("no longer available", output)


@unittest.skipUnless(os.getenv("RUN_LIVE_TESTS") == "1" and config.gemini_configured(),
                     "set RUN_LIVE_TESTS=1 and a Gemini key to run the real agent")
class LiveAgent(unittest.IsolatedAsyncioTestCase):
    async def test_agent_creates_a_card(self):
        try:
            result = await main.ask_agent("torvalds", "auto")
        finally:
            await main.runner.close()
        self.assertEqual(result and result.get("card_url"), cards.card_url("torvalds"), result)


if __name__ == "__main__":
    unittest.main()
