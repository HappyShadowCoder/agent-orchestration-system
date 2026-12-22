from unittest.mock import MagicMock, patch

from langgraph.checkpoint.memory import MemorySaver
from langgraph.types import Command

from app.agents.graph import build_graph, make_initial_state
from app.agents.supervisor import SupervisorDecision
from app.agents.workers import SecurityAssessment, StyleReview


def _mock_structured_llm(response):
    llm = MagicMock()
    structured = MagicMock()
    structured.invoke.return_value = response
    llm.with_structured_output.return_value = structured
    return llm


def _supervisor_sequence_llm(decisions):
    llm = MagicMock()
    structured = MagicMock()
    structured.invoke.side_effect = decisions
    llm.with_structured_output.return_value = structured
    return llm


def test_graph_completes_clean_pr_without_hitl():
    decisions = [
        SupervisorDecision(next_worker="security", confidence_score=0.95, reasoning="Scan security first"),
        SupervisorDecision(next_worker="performance_style", confidence_score=0.95, reasoning="Check guidelines"),
        SupervisorDecision(next_worker="test_runner", confidence_score=0.95, reasoning="Run tests"),
        SupervisorDecision(
            next_worker="FINISH",
            confidence_score=0.98,
            reasoning="All checks done",
            final_summary="Clean PR approved automatically.",
        ),
    ]

    fake_overview = {
        "verdict": "looks_good",
        "what_changed": "Added a clean helper function.",
        "headline": "Safe to merge.",
        "key_risks": [],
        "next_step": "Merge when ready.",
    }
    with (
        patch("app.agents.supervisor.get_supervisor_llm", return_value=_supervisor_sequence_llm(decisions)),
        patch("app.agents.supervisor.generate_review_overview", return_value=fake_overview) as mock_ov,
        patch("app.agents.supervisor.store_episodic_memory") as mock_store,
        patch(
            "app.agents.workers.get_worker_llm",
            side_effect=[
                _mock_structured_llm(SecurityAssessment(findings=[], summary="No issues")),
                _mock_structured_llm(StyleReview(findings=[], summary="Looks clean")),
            ],
        ),
        patch("app.agents.workers.lookup_coding_guidelines") as mock_guidelines,
        patch("app.agents.workers.run_sandboxed_pytest") as mock_pytest,
        patch("app.agents.workers.log_tool_call"),
    ):
        mock_guidelines.invoke.return_value = {"guidelines": [], "past_lessons": []}
        mock_pytest.invoke.return_value = {"status": "passed", "exit_code": 0, "summary": "ok"}

        graph = build_graph(checkpointer=MemorySaver())
        state = make_initial_state("t-clean", "Clean helper", "+ def ok() -> int:\n+     return 1")
        result = graph.invoke(state, config={"configurable": {"thread_id": "t-clean"}})

        assert result["final_summary"] == "Clean PR approved automatically."
        assert result["review_overview"]["verdict"] == "looks_good"
        assert result["human_decision"] is None
        assert result["test_results"]["status"] == "passed"
        mock_ov.assert_called_once()
        mock_store.assert_called_once()


def test_graph_pauses_with_interrupt_and_resumes_on_critical_finding():
    decisions = [
        SupervisorDecision(next_worker="security", confidence_score=0.95, reasoning="Run security"),
        # After security flags critical & HITL resumes, Supervisor finishes with human decision
        SupervisorDecision(
            next_worker="FINISH",
            confidence_score=0.99,
            reasoning="Human decided to block merge",
            final_summary="Blocked per human security review.",
        ),
    ]

    with (
        patch("app.agents.supervisor.get_supervisor_llm", return_value=_supervisor_sequence_llm(decisions)),
        patch("app.agents.supervisor.generate_review_overview", return_value={"verdict": "action_required", "what_changed": "Added SQL query", "headline": "Block merge", "key_risks": ["SQLi"], "next_step": "Parameterize query"}),
        patch("app.agents.supervisor.store_episodic_memory"),
        patch("app.agents.supervisor.SessionLocal") as mock_session_cls,
        patch(
            "app.agents.workers.get_worker_llm",
            return_value=_mock_structured_llm(SecurityAssessment(findings=[], summary="Static caught SQLi")),
        ),
        patch("app.agents.workers.log_tool_call"),
    ):
        # Mock DB session inside hitl_escalation_node so unit test needs no external DB write
        mock_db = MagicMock()
        mock_db.query.return_value.filter.return_value.first.return_value = None
        mock_session_cls.return_value = mock_db

        graph = build_graph(checkpointer=MemorySaver())
        cfg = {"configurable": {"thread_id": "t-hitl"}}
        state = make_initial_state(
            "t-hitl",
            "Unsafe invoice query",
            '+ cursor.execute(f"SELECT * FROM invoices WHERE id={invoice_id}")',
        )

        # 1. First invoke should pause at hitl_escalation via interrupt()
        paused = graph.invoke(state, config=cfg)
        assert "__interrupt__" in paused
        snapshot = graph.get_state(cfg)
        assert "hitl_escalation" in snapshot.next

        # 2. Resume with Command(resume=...)
        resumed = graph.invoke(
            Command(resume={"decision": "approved", "feedback": "Block PR until parameterized"}),
            config=cfg,
        )
        assert resumed["human_decision"] == "approved"
        assert resumed["human_feedback"] == "Block PR until parameterized"
        assert resumed["final_summary"] == "Blocked per human security review."
