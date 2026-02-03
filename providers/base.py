from abc import ABC, abstractmethod


class NotificationProvider(ABC):
    """
    Base interface for all notification providers.
    """

    @abstractmethod
    def send(self, user_id: str, payload: dict) -> None:
        """
        Send a notification.

        Must raise an exception on failure.
        """
        pass
