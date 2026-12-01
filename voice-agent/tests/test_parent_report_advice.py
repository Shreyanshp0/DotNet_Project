"""Parent advice questions are answered from the report guidance, not the data worker."""

from unittest.mock import AsyncMock, MagicMock

import pytest

from apps.agent import mindcare_prompts
from apps.agent.language import Language
from apps.agent.mindcare_assistant import MindCareAssistant
from packages.core.config import Settings


@pytest.mark.asyncio
async def test_parent_advice_question_skips_worker() -> None:
    worker = MagicMock()
    worker.handle_turn = AsyncMock()
    assistant = MindCareAssistant(settings=Settings(), mode="parent_buddy", worker_runtime=worker)

    decision = await assistant.evaluate_capability("What should I do about the wellbeing report?")

    assert decision.requires_capability is False
    worker.handle_turn.assert_not_called()


def test_parent_context_keeps_more_report_guidance_than_child() -> None:
    context = "x" * 3000 + "END"
    parent = mindcare_prompts.turn_context("parent_buddy", Language.ENGLISH, None, backend_context=context)
    child = mindcare_prompts.turn_context("child_buddy", Language.ENGLISH, None, backend_context=context)

    assert "END" in parent
    assert "END" not in child
