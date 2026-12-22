import json
import logging
from typing import Any

from langgraph.types import Command

from app.agents.graph import get_graph, make_initial_state
from app.db.postgres import PRRun, SessionLocal, init_db
from app.worker.celery_app import celery_app
from app.worker.events import publish_run_event

logger = logging.getLogger(__name__)


def _serialize_node_update(node_name: str, update: Any) -> dict[str, Any]:
    """Convert a LangGraph node update dict into a compact, JSON-safe event payload."""
    if not isinstance(update, dict):
        return {"node": node_name, "summary": str(update)[:400]}

    messages = update.get("messages") or []
    last_message = None
    if messages:
        msg = messages[-1]
        last_message = getattr(msg, "content", str(msg))

    payload: dict[str, Any] = {
        "node": node_name,
        "message": last_message,
        "next_worker": update.get("next_worker"),
        "iteration_count": update.get("iteration_count"),
        "confidence_score": update.get("confidence_score"),
        "requires_hitl": update.get("requires_hitl"),
        "human_decision": update.get("human_decision"),
        "final_summary": update.get("final_summary"),
    }
    if "security_findings" in update:
        payload["security_findings_count"] = len(update["security_findings"] or [])
        payload["security_findings"] = update["security_findings"]
    if "style_findings" in update:
        payload["style_findings_count"] = len(update["style_findings"] or [])
        payload["style_findings"] = update["style_findings"]
    if "test_results" in update:
        payload["test_results"] = update["test_results"]
    return {k: v for k, v in payload.items() if v is not None}


def _stream_and_finalize(thread_id: str, graph_input: Any) -> dict[str, Any]:
    """Stream a LangGraph execution (initial or resumed), emitting Redis events and updating Postgres."""
    graph = get_graph()
    config = {"configurable": {"thread_id": thread_id}}
    interrupted_payload: dict[str, Any] | None = None

    for chunk in graph.stream(graph_input, config=config, stream_mode="updates"):
        for node_name, update in chunk.items():
            if node_name == "__interrupt__":
                # LangGraph emits a tuple of Interrupt objects when interrupt() pauses execution
                raw_interrupt = update[0] if isinstance(update, (tuple, list)) and update else update
                interrupted_payload = getattr(raw_interrupt, "value", {"detail": str(raw_interrupt)})
                publish_run_event(
                    thread_id,
                    "interrupted",
                    {
                        "node": "hitl_escalation",
                        "status": "awaiting_human",
                        "escalation": interrupted_payload,
                        "message": f"Paused for human approval: {interrupted_payload.get('reason', '')}",
                    },
                )
                continue

            serialized = _serialize_node_update(node_name, update)
            publish_run_event(thread_id, "node_update", serialized)

    snapshot = graph.get_state(config)
    values = snapshot.values or {}

    db = SessionLocal()
    try:
        pr_run = db.query(PRRun).filter(PRRun.thread_id == thread_id).first()
        if snapshot.next or interrupted_payload is not None:
            if pr_run:
                pr_run.status = "awaiting_human"
                db.commit()
            return {"status": "awaiting_human", "thread_id": thread_id, "escalation": interrupted_payload}

        final_summary = values.get("final_summary") or "PR triage completed."
        review_overview = values.get("review_overview")
        if pr_run:
            pr_run.status = "completed"
            pr_run.final_summary = final_summary
            if review_overview:
                pr_run.review_overview_json = json.dumps(review_overview)
            db.commit()
    finally:
        db.close()

    publish_run_event(
        thread_id,
        "completed",
        {
            "status": "completed",
            "final_summary": final_summary,
            "review_overview": review_overview,
            "security_findings_count": len(values.get("security_findings") or []),
            "style_findings_count": len(values.get("style_findings") or []),
            "test_results": values.get("test_results"),
            "human_decision": values.get("human_decision"),
        },
    )
    return {"status": "completed", "thread_id": thread_id, "final_summary": final_summary}


def _mark_failed(thread_id: str, error_msg: str) -> None:
    db = SessionLocal()
    try:
        pr_run = db.query(PRRun).filter(PRRun.thread_id == thread_id).first()
        if pr_run:
            pr_run.status = "failed"
            pr_run.final_summary = f"Execution failed: {error_msg}"
            db.commit()
    finally:
        db.close()
    publish_run_event(thread_id, "failed", {"status": "failed", "error": error_msg})


@celery_app.task(name="aos.run_pr_triage", bind=True)
def run_pr_triage_task(self, thread_id: str) -> dict[str, Any]:
    """Celery task: execute a new PR triage workflow via LangGraph."""
    init_db()
    db = SessionLocal()
    try:
        pr_run = db.query(PRRun).filter(PRRun.thread_id == thread_id).first()
        if not pr_run:
            raise ValueError(f"PRRun not found for thread_id={thread_id}")
        pr_title = pr_run.pr_title
        diff_text = pr_run.diff_text
        repo_full_name = pr_run.repo_full_name
        pr_number = pr_run.pr_number
        pr_run.status = "running"
        db.commit()
    finally:
        db.close()

    publish_run_event(
        thread_id,
        "started",
        {"status": "running", "pr_title": pr_title, "message": f"Starting PR triage for '{pr_title}'"},
    )

    try:
        initial_state = make_initial_state(
            thread_id=thread_id,
            pr_title=pr_title,
            diff_text=diff_text,
            repo_full_name=repo_full_name,
            pr_number=pr_number,
        )
        return _stream_and_finalize(thread_id, initial_state)
    except Exception as exc:
        logger.exception("PR triage failed for thread_id=%s", thread_id)
        _mark_failed(thread_id, str(exc))
        raise


@celery_app.task(name="aos.resume_pr_triage", bind=True)
def resume_pr_triage_task(
    self,
    thread_id: str,
    decision: str,
    feedback: str = "",
) -> dict[str, Any]:
    """Celery task: resume a paused LangGraph run after human escalation resolution."""
    init_db()
    db = SessionLocal()
    try:
        pr_run = db.query(PRRun).filter(PRRun.thread_id == thread_id).first()
        if not pr_run:
            raise ValueError(f"PRRun not found for thread_id={thread_id}")
        pr_run.status = "running"
        db.commit()
    finally:
        db.close()

    publish_run_event(
        thread_id,
        "resumed",
        {
            "status": "running",
            "decision": decision,
            "feedback": feedback,
            "message": f"Resuming after human decision: {decision.upper()}",
        },
    )

    try:
        resume_cmd = Command(resume={"decision": decision, "feedback": feedback})
        return _stream_and_finalize(thread_id, resume_cmd)
    except Exception as exc:
        logger.exception("Resume failed for thread_id=%s", thread_id)
        _mark_failed(thread_id, str(exc))
        raise
