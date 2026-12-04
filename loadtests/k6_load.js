import http from "k6/http";
import { check, sleep } from "k6";

export const options = {
  stages: [
    { duration: "30s", target: 10 },
    { duration: "30s", target: 50 },
    { duration: "30s", target: 100 },
    { duration: "20s", target: 0 },
  ],
  thresholds: {
    http_req_duration: ["p(95)<500", "p(99)<1000"],
    http_req_failed: ["rate<0.05"],
  },
};

const BASE_URL = __ENV.BASE_URL || "http://localhost:8000";
const TOKEN = __ENV.LOADTEST_JWT || "";

export default function () {
  const key = `k6-${__VU}-${__ITER}-${Date.now()}`;
  const res = http.post(
    `${BASE_URL}/api/v1/notifications`,
    JSON.stringify({
      event_type: "loadtest.k6",
      payload: {
        subject: "k6 benchmark",
        title: "k6 benchmark",
        message: "Load test message",
      },
      channels: ["email", "inapp"],
      recipients: { email: "loadtest@example.com" },
      idempotency_key: key,
    }),
    {
      headers: {
        "Content-Type": "application/json",
        Authorization: `Bearer ${TOKEN}`,
      },
    }
  );

  check(res, {
    "accepted or rate-limited": (r) => r.status === 202 || r.status === 429,
  });
  sleep(0.2);
}
