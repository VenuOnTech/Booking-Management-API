import json
import logging
from typing import Any

api_logger = logging.getLogger("api")


def send_booking_event(event_type: str, payload: dict[str, Any]) -> None:
    api_logger.info(
        json.dumps(
            {
                "event": "booking_notification",
                "notification_type": event_type,
                **payload,
            },
            default=str,
        )
    )