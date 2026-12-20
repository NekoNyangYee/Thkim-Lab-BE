from unittest.mock import patch

from fastapi.testclient import TestClient


ORIGIN = "http://localhost:5173"


def main():
    from chat.main import app
    from chat.repositories.accounts import issue_account
    from chat.repositories.database import init_db

    init_db()
    issue_account("panel-test-default", "user")
    admin_password = issue_account("panel-test-admin", "admin")
    output_limits = []

    async def reply(messages, max_tokens, model, mode, cache_prompt=False):
        output_limits.append(max_tokens)
        yield "hello"

    with TestClient(app, headers={"Origin": ORIGIN}) as admin_client, patch(
        "chat.services.generation.stream_reply", reply,
    ), patch("chat.api.socket.resolve_available", side_effect=lambda model: model):
        def login(client, username, password):
            return client.post("/api/login", json={"username": username, "password": password})

        assert admin_client.get("/api/admin/accounts").status_code == 401
        login(admin_client, "panel-test-admin", admin_password).raise_for_status()
        listed = admin_client.get("/api/admin/accounts", params={"q": "PANEL-TEST-DEFAULT"})
        assert listed.headers["Cache-Control"] == "no-store"
        default = listed.json()["accounts"][0]
        assert (default["daily_limit"], default["max_output_tokens"]) == (30, 768)
        assert default["enabled"] is True
        first_page = admin_client.get("/api/admin/accounts", params={"q": "panel-test-", "limit": 1}).json()
        assert len(first_page["accounts"]) == 1 and first_page["total"] == 2
        admin_id = admin_client.get("/api/admin/accounts", params={"q": "panel-test-admin"}).json()["accounts"][0]["id"]
        assert admin_client.patch(f"/api/admin/accounts/{admin_id}", json={"enabled": False}).status_code == 403

        body = {"username": "panel-test-user"}
        assert admin_client.post("/api/admin/accounts", json=body, headers={"Origin": "https://example.net"}).status_code == 403
        created = admin_client.post("/api/admin/accounts", json=body)
        assert created.status_code == 201 and created.headers["Cache-Control"] == "no-store"
        password = created.json()["password"]
        assert admin_client.post("/api/admin/accounts", json=body).status_code == 409
        row = admin_client.get("/api/admin/accounts", params={"q": "panel-test-user"}).json()["accounts"][0]
        assert {"password", "password_hash", "digest"}.isdisjoint(row)
        path = f"/api/admin/accounts/{row['id']}"
        admin_client.patch(path, json={"daily_request_limit": 1, "output_token_limit": 42}).raise_for_status()

        user = TestClient(app, headers={"Origin": ORIGIN})
        try:
            login(user, body["username"], password).raise_for_status()
            assert user.get("/api/admin/accounts").status_code == 403
            assert user.patch(path, json={"enabled": False}).status_code == 403
            profile = user.get("/api/me").json()
            assert (profile["daily_limit"], profile["max_output_tokens"]) == (1, 42)

            with user.websocket_connect("/api/chat") as socket:
                socket.send_json({"content": "Hello"})
                assert socket.receive_json()["type"] == "chat"
                assert socket.receive_json() == {"type": "delta", "text": "hello"}
                assert socket.receive_json()["type"] == "done"
            with user.websocket_connect("/api/chat") as socket:
                socket.send_json({"content": "Second chat"})
                assert socket.receive_json()["type"] == "error"
            assert output_limits == [42]
            managed = admin_client.get("/api/admin/accounts", params={"q": body["username"]}).json()["accounts"][0]
            assert managed["used"] == managed["saved_chats"] == managed["active_sessions"] == 1
            assert managed["last_login_at"] is not None

            revoked = admin_client.post(path + "/revoke-sessions").json()
            assert revoked["revoked_sessions"] == 1 and user.get("/api/me").status_code == 401
            login(user, body["username"], password).raise_for_status()
            admin_client.patch(path, json={"enabled": False}).raise_for_status()
            assert user.get("/api/me").status_code == 401
            assert login(user, body["username"], password).status_code == 401
            admin_client.patch(path, json={"enabled": True, "daily_request_limit": None, "output_token_limit": None}).raise_for_status()
            login(user, body["username"], password).raise_for_status()
            profile = user.get("/api/me").json()
            assert (profile["daily_limit"], profile["max_output_tokens"], profile["used"]) == (30, 768, 1)
        finally:
            user.close()


if __name__ == "__main__":
    main()
