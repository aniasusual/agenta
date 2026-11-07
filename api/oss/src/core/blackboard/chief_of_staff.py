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
        tasks: List[BlackboardTask] = await self.service.list_tasks(project_id=project_id)
        approvals = await self.service.list_approvals(project_id=project_id, status=ApprovalStatus.PENDING)
        artifacts = await self.service.list_artifacts(project_id=project_id)

        backlog = [t for t in tasks if t.status == TaskStatus.BACKLOG]
        in_progress = [t for t in tasks if t.status == TaskStatus.IN_PROGRESS]
        review = [t for t in tasks if t.status == TaskStatus.REVIEW]
        done = [t for t in tasks if t.status == TaskStatus.DONE]
        blocked = [t for t in tasks if t.status == TaskStatus.BLOCKED]

        summary = f"Company Status: {len(done)} tasks completed, {len(in_progress)} currently in progress."
        if blocked:
            summary += f" {len(blocked)} tasks are waiting on dependencies."
        if approvals:
            summary += f" Attention required: {len(approvals)} action(s) waiting in Founder Inbox."

        return {
            "summary": summary,
            "metrics": {
                "total_tasks": len(tasks),
                "backlog": len(backlog),
                "in_progress": len(in_progress),
                "review": len(review),
                "done": len(done),
                "blocked": len(blocked),
                "pending_approvals": len(approvals),
                "total_artifacts": len(artifacts),
            },
            "pending_approvals": [a.model_dump() for a in approvals],
            "active_tasks": [t.model_dump() for t in in_progress],
            "blocked_tasks": [t.model_dump() for t in blocked],
            "recent_artifacts": [a.model_dump() for a in artifacts[:5]],
        }
