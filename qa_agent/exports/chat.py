import json
import os
from pathlib import Path

from qa_agent.logic.reasoning import HeuristicReasoner, OpenAIResponsesReasoner


def _heuristic_chat_fallback(report_data: dict, query: str) -> str:
    """Stable public helper used by CLI/API tests when no LLM key is configured."""
    return HeuristicReasoner().chat_about_run(report_data, query)

def ask_chat(run_id: str, query: str, output_dir: str = "artifacts") -> str:
    report_file = Path(output_dir) / run_id / "report.json"
    if not report_file.exists():
        return f"Error: Report for run {run_id} not found at {report_file}"
        
    try:
        report_data = json.loads(report_file.read_text(encoding="utf-8"))
    except Exception as exc:
        return f"Error reading report: {exc}"

    reasoner: object = OpenAIResponsesReasoner() if os.getenv("OPENAI_API_KEY", "") else HeuristicReasoner()
    return reasoner.chat_about_run(report_data, query)  # type: ignore[attr-defined]
