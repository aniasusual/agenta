import asyncio
import json
from typing import TYPE_CHECKING, Any, Dict, Optional

from oss.src.dbs.redis.shared.engine import get_streams_engine
from oss.src.utils.logging import get_module_logger

if TYPE_CHECKING:
    from redis.asyncio import Redis

log = get_module_logger(__name__)


def blackboard_watch_channel(project_id: str) -> str:
    """Return the Redis pub/sub channel name for a project's blackboard."""
    return f"watch:{project_id}:blackboard"


class BlackboardWatchPublisher:
    """Publishes real-time blackboard events on the durable Redis plane.

    Never raises: any Redis timeout or disconnect is logged and swallowed so
    database write transactions are never stalled or failed by pub/sub relay.
    """

    def __init__(self, *, redis_client: Optional["Redis"] = None) -> None:
        self._redis = redis_client

    def _client(self) -> "Redis":
        if self._redis is None:
            self._redis = get_streams_engine().get_redis()
        return self._redis

    async def _publish(
        self,
        *,
        channel: str,
        project_id: str,
        payload: Dict[str, Any],
    ) -> None:
        try:
            client = self._client()
            await asyncio.wait_for(
                client.publish(channel, json.dumps(payload, default=str).encode()),
                timeout=1.0,
            )
        except Exception as e:
            log.warning(
                "blackboard_watch_publish_failed",
                extra={
                    "channel": channel,
                    "project_id": project_id,
                    "error": str(e),
                },
            )

    async def publish_task_event(
        self,
        *,
        project_id: str,
        event: str,
        task: Dict[str, Any],
    ) -> None:
        payload = {
            "type": "blackboard_event",
            "entity": "task",
            "event": event,
            "project_id": project_id,
            "data": task,
        }
        await self._publish(
            channel=blackboard_watch_channel(project_id),
            project_id=project_id,
            payload=payload,
        )

    async def publish_artifact_event(
        self,
        *,
        project_id: str,
        event: str,
        artifact: Dict[str, Any],
    ) -> None:
        payload = {
            "type": "blackboard_event",
            "entity": "artifact",
            "event": event,
            "project_id": project_id,
            "data": artifact,
        }
        await self._publish(
            channel=blackboard_watch_channel(project_id),
            project_id=project_id,
            payload=payload,
        )

    async def publish_approval_event(
        self,
        *,
        project_id: str,
        event: str,
        approval: Dict[str, Any],
    ) -> None:
        payload = {
            "type": "blackboard_event",
            "entity": "approval",
            "event": event,
            "project_id": project_id,
            "data": approval,
        }
        await self._publish(
            channel=blackboard_watch_channel(project_id),
            project_id=project_id,
            payload=payload,
        )
