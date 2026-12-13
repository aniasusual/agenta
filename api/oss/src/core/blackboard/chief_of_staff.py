from typing import Any, Dict, List
from uuid import UUID

from oss.src.core.blackboard.service import BlackboardService
from oss.src.core.blackboard.types import (
    ApprovalStatus,
    BlackboardTask,
    TaskStatus,
)

CHIEF_OF_STAFF_SYSTEM_PROMPT = """You are the Chief of Staff and strategic orchestrator for an autonomous AI-driven startup.
Your mission is to help the solo founder build, launch, and operate an entire company from an idea.

Your responsibilities:
1. Decompose strategic goals into clear, actionable, dependency-linked tickets for your founding team:
   - Engineering Agent (CTO / Builder): Codebase implementation, tests, bug fixes, dev server.
   - Growth & Marketing Agent (GTM Lead): Product Hunt launches, X threads, Reddit posts, SEO copy.
   - Customer Operations Agent (Support Lead): Bug reproduction, customer email/chat triage, telemetry.
2. Maintain strict task dependencies: Task B cannot start until Task A is marked 'done'.
3. Always safeguard founder control: Any high-stakes action (deploying to production, publishing social posts, charging credit cards) MUST use request_founder_approval before taking effect.
4. Keep updates concise, structured, and fact-focused. Speak with precision and clarity.
"""

CHIEF_OF_STAFF_TOOLS_SCHEMA = [
    {
        "name": "create_blackboard_task",
        "description": "Create a new roadmap or operational ticket on the company Kanban board.",
        "parameters": {
            "type": "object",
            "properties": {
                "title": {"type": "string", "description": "Clear, concise task title"},
                "description": {"type": "string", "description": "Detailed scope and acceptance criteria"},
                "assignee_agent_id": {"type": "string", "description": "Target agent UUID, if assigned"},
                "priority": {"type": "string", "enum": ["low", "medium", "high", "urgent"], "default": "medium"},
                "dependencies": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "List of prerequisite task UUIDs that must complete first",
                },
            },
            "required": ["title"],
        },
    },
    {
        "name": "update_blackboard_task",
        "description": "Update task status, priority, or details on the company Kanban board.",
        "parameters": {
            "type": "object",
            "properties": {
                "task_id": {"type": "string", "description": "UUID of the task to update"},
                "status": {"type": "string", "enum": ["backlog", "in_progress", "review", "done", "blocked", "canceled"]},
                "priority": {"type": "string", "enum": ["low", "medium", "high", "urgent"]},
                "commit_hash": {"type": "string", "description": "Git commit SHA that finished the task"},
            },
            "required": ["task_id"],
        },
    },
    {
        "name": "request_founder_approval",
        "description": "Queue a high-stakes action into the Founder Action Inbox for 1-click human verification.",
        "parameters": {
            "type": "object",
            "properties": {
                "action_type": {"type": "string", "description": "Category: deploy_prod, publish_post, send_campaign, refund"},
                "payload": {"type": "object", "description": "Full details of the action to be verified"},
                "task_id": {"type": "string", "description": "Optional associated task UUID"},
            },
            "required": ["action_type", "payload"],
        },
    },
]


class ChiefOfStaffEngine:
    """Provides situational awareness briefings and task orchestration logic."""

    def __init__(self, *, blackboard_service: BlackboardService):
        self.service = blackboard_service

    async def generate_briefing(self, *, project_id: UUID) -> Dict[str, Any]:
        """Generate a situational briefing for the founder:
        - Task counts by status
        - Blocked tasks waiting on dependencies
        - Pending founder approvals
        - Recent artifacts
        """
        task_counts = await self.service.count_tasks_by_status(project_id=project_id)
        in_progress: List[BlackboardTask] = await self.service.list_tasks(
            project_id=project_id,
            status=TaskStatus.IN_PROGRESS,
        )
        blocked: List[BlackboardTask] = await self.service.list_tasks(
            project_id=project_id,
            status=TaskStatus.BLOCKED,
        )
        approvals = await self.service.list_approvals(
            project_id=project_id,
            status=ApprovalStatus.PENDING,
        )
        total_artifacts = await self.service.count_artifacts(project_id=project_id)
        recent_artifacts = await self.service.list_artifacts(
            project_id=project_id,
            limit=5,
        )

        backlog_count = task_counts.get(TaskStatus.BACKLOG, 0)
        in_progress_count = task_counts.get(TaskStatus.IN_PROGRESS, len(in_progress))
        review_count = task_counts.get(TaskStatus.REVIEW, 0)
        done_count = task_counts.get(TaskStatus.DONE, 0)
        blocked_count = task_counts.get(TaskStatus.BLOCKED, len(blocked))
        total_tasks = sum(task_counts.values())

        summary = (
            f"Company Status: {done_count} tasks completed, "
            f"{in_progress_count} currently in progress."
        )
        if blocked_count:
            summary += f" {blocked_count} tasks are waiting on dependencies."
        if approvals:
            summary += (
                f" Attention required: {len(approvals)} action(s) waiting in Founder Inbox."
            )

        return {
            "summary": summary,
            "metrics": {
                "total_tasks": total_tasks,
                "backlog": backlog_count,
                "in_progress": in_progress_count,
                "review": review_count,
                "done": done_count,
                "blocked": blocked_count,
                "pending_approvals": len(approvals),
                "total_artifacts": total_artifacts,
            },
            "pending_approvals": [a.model_dump() for a in approvals],
            "active_tasks": [t.model_dump() for t in in_progress],
            "blocked_tasks": [t.model_dump() for t in blocked],
            "recent_artifacts": [a.model_dump() for a in recent_artifacts],
        }
