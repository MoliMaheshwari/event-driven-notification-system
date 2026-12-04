"""Locust load test for the Notification Service.

Run locally against a running stack:
  locust -f loadtests/locustfile.py --host http://localhost:8000
Example staged runs (Section 26):
  10 users:  locust -f loadtests/locustfile.py --headless -u 10 -r 2 -t 60s --host http://localhost:8000
  50 users:  locust -f loadtests/locustfile.py --headless -u 50 -r 10 -t 120s --host http://localhost:8000
  100 users: locust -f loadtests/locustfile.py --headless -u 100 -r 20 -t 120s --host http://localhost:8000
"""
from __future__ import annotations

import os
import uuid

from locust import HttpUser, between, task


class NotificationApiUser(HttpUser):
    wait_time = between(0.1, 0.5)

    def on_start(self) -> None:
        self.token = os.environ.get("LOADTEST_JWT", "")
        self.api_key = os.environ.get("LOADTEST_API_KEY", "")
        self.headers = {}
        if self.token:
            self.headers["Authorization"] = f"Bearer {self.token}"
        elif self.api_key:
            self.headers["X-API-Key"] = self.api_key
        self.created_ids: list[int] = []

    @task(6)
    def submit_notification(self) -> None:
        key = f"load-{uuid.uuid4().hex}"
        payload = {
            "event_type": "loadtest.ping",
            "payload": {
                "subject": "Load Test",
                "title": "Load Test",
                "message": "Synthetic benchmark notification",
            },
            "channels": ["email", "inapp"],
            "recipients": {"email": "loadtest@example.com"},
            "idempotency_key": key,
        }
        with self.client.post(
            "/api/v1/notifications",
            json=payload,
            headers=self.headers,
            catch_response=True,
        ) as resp:
            if resp.status_code == 202:
                event_id = resp.json().get("event_id")
                if event_id:
                    self.created_ids.append(event_id)
                resp.success()
            elif resp.status_code == 429:
                # Expected controlled backpressure when ingest quota is exceeded
                resp.success()
            else:
                resp.failure(f"Unexpected status {resp.status_code}: {resp.text}")

    @task(2)
    def check_notification_status(self) -> None:
        if not self.created_ids:
            return
        event_id = self.created_ids[-1]
        self.client.get(
            f"/api/v1/notifications/{event_id}",
            headers=self.headers,
            name="/api/v1/notifications/[id]",
        )

    @task(2)
    def poll_inbox(self) -> None:
        self.client.get("/api/v1/inbox?limit=10", headers=self.headers)
