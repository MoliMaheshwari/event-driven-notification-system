from providers.base import NotificationProvider


class InAppProvider(NotificationProvider):
    def send(self, user_id: str, payload: dict) -> None:
        print(f"[IN-APP] Stored for {user_id}: {payload}")
