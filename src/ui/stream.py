"""
Event queue for streaming real-time updates from the agent to the UI.
"""

import queue
import time

EVENT_QUEUE: "queue.Queue[dict]" = queue.Queue()

# Push an event to the queue with a type, message, optional data, and timestamp.
def push(event_type: str, message: str, data=None):
    EVENT_QUEUE.put({
        "type": event_type,
        "message": message,
        "data": data,
        "ts": time.time(),
    })
