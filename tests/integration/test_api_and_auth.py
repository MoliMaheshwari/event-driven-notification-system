def test_unauthenticated_requests_rejected(client):
    assert client.post("/api/v1/notifications", json={}).status_code == 401
    assert client.get("/api/v1/notifications").status_code == 401
    assert client.get("/api/v1/inbox").status_code == 401
    assert client.get("/api/v1/stats").status_code == 401
    assert client.get("/api/v1/admin/dead-letters").status_code == 401


def test_api_key_token_exchange_and_revocation(client, user_api_key, admin_headers):
    # API key authenticates directly
    resp = client.get("/api/v1/notifications", headers={"X-API-Key": user_api_key})
    assert resp.status_code == 200

    # Exchange API key for JWT
    tok_resp = client.post("/api/v1/auth/token", headers={"X-API-Key": user_api_key})
    assert tok_resp.status_code == 200
    token = tok_resp.json()["access_token"]
    assert tok_resp.json()["user_id"] == "svc-orders"

    # JWT works
    jwt_headers = {"Authorization": f"Bearer {token}"}
    assert client.get("/api/v1/notifications", headers=jwt_headers).status_code == 200

    # Revoke JWT
    assert client.post("/api/v1/auth/revoke", headers=jwt_headers).status_code == 204
    assert client.get("/api/v1/notifications", headers=jwt_headers).status_code == 401

    # Admin can create & revoke an API key
    create_resp = client.post(
        "/api/v1/auth/api-keys",
        headers=admin_headers,
        json={"owner_id": "svc-billing", "name": "billing-key", "role": "user"},
    )
    assert create_resp.status_code == 201
    created_key = create_resp.json()
    assert client.get("/api/v1/notifications", headers={"X-API-Key": created_key["raw_key"]}).status_code == 200

    del_resp = client.delete(
        f"/api/v1/auth/api-keys/{created_key['id']}",
        headers=admin_headers,
    )
    assert del_resp.status_code == 204
    assert client.get("/api/v1/notifications", headers={"X-API-Key": created_key["raw_key"]}).status_code == 401


def test_tenant_isolation_and_admin_rbac(client, user_headers, other_user_headers, admin_headers):
    create_resp = client.post(
        "/api/v1/notifications",
        headers=user_headers,
        json={
            "event_type": "invoice.ready",
            "payload": {"title": "Invoice", "message": "Ready"},
            "channels": ["inapp"],
            "idempotency_key": "inv-1",
        },
    )
    assert create_resp.status_code == 202
    event_id = create_resp.json()["event_id"]

    # Other user cannot read event, attempts, or retry it
    assert client.get(f"/api/v1/notifications/{event_id}", headers=other_user_headers).status_code == 403
    assert client.get(f"/api/v1/notifications/{event_id}/attempts", headers=other_user_headers).status_code == 403
    assert client.post(f"/api/v1/notifications/{event_id}/retry", headers=other_user_headers).status_code == 403
    assert client.get("/api/v1/notifications?user_id=user-alice", headers=other_user_headers).status_code == 403

    # Non-admin cannot access stats or admin endpoints
    assert client.get("/api/v1/stats", headers=user_headers).status_code == 403
    assert client.get("/api/v1/stats/failures", headers=user_headers).status_code == 403
    assert client.get("/api/v1/stats/latency", headers=user_headers).status_code == 403
    assert client.get("/api/v1/admin/dead-letters", headers=user_headers).status_code == 403

    # Admin can inspect event and stats
    assert client.get(f"/api/v1/notifications/{event_id}", headers=admin_headers).status_code == 200
    assert client.get("/api/v1/stats", headers=admin_headers).status_code == 200
    assert client.get("/api/v1/stats/failures", headers=admin_headers).status_code == 200
    assert client.get("/api/v1/stats/latency", headers=admin_headers).status_code == 200
