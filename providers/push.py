from providers.base import NotificationProvider


class PushProvider(NotificationProvider):
    def send(self, user_id: str, payload: dict) -> None:
        print(f"[PUSH] Sent to {user_id}: {payload}")
