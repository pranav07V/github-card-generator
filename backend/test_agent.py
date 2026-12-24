"""Agent setup tests, plus an opt-in live run (RUN_LIVE_TESTS=1 uses Gemini quota)."""
import os
import unittest

import cards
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
