"""Регрессии общей политики исправления сборки A2.2/A3.2."""

import pytest

from app.modules.agent.fix_loop import FixLoop, FixLoopStopped
from tests.fake_project_tools import build_error, build_ok, latex_error


@pytest.mark.parametrize("remaining", [("B",), ("C", "B")])
def test_partial_progress_can_continue(remaining: tuple[str, ...]) -> None:
    policy = FixLoop()
    policy.check(build_error(latex_error("A"), latex_error("B")))
    policy.check(build_error(*(latex_error(message) for message in remaining)))


def test_same_message_at_different_location_is_not_repeated() -> None:
    policy = FixLoop()
    policy.check(build_error(latex_error("A", line=1)))
    policy.check(build_error(latex_error("A", line=2)))
    policy.check(build_error(latex_error("A", line=2, file="other.tex")))


def test_success_resets_previous_errors_and_budget() -> None:
    policy = FixLoop()
    policy.check(build_error(latex_error("A")))
    policy.check(build_ok())
    policy.check(build_error(latex_error("A")))
    with pytest.raises(FixLoopStopped, match="повторилась"):
        policy.check(build_error(latex_error("A")))
