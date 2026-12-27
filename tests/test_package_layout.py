from qa_agent.agent import AutonomousTestingAgent
from qa_agent.browser import BrowserUnavailable
from qa_agent.models import RunRequest


def test_public_imports_still_resolve() -> None:
    assert AutonomousTestingAgent is not None
    assert BrowserUnavailable is not None
    assert RunRequest(url="https://qa.target.test").url == "https://qa.target.test"
