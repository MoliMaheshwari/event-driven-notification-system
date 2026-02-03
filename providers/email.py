import time
from providers.base import NotificationProvider


class EmailProvider(NotificationProvider):
    def send(self, user_id: str, payload: dict) -> None:
        time.sleep(0.1)
        print(f"[EMAIL] Sent to {user_id}: {payload}")
