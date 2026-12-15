import json
import os
from uuid import uuid4

import httpx
from websockets.sync.client import connect

from chat.repositories.accounts import issue_account


ORIGIN = "http://localhost:5173"
BASE_URL = os.getenv("TEST_CHAT_BASE_URL", "http://127.0.0.1:18100")


def watch(ticket):
    with connect("ws" + BASE_URL.removeprefix("http") + "/api/chat", origin=ORIGIN) as socket:
        socket.send(json.dumps({"watch_chat_id": str(uuid4()), "socket_ticket": ticket}))
        return json.loads(socket.recv(timeout=5))["type"]


def main():
    with httpx.Client(base_url=BASE_URL, headers={"Origin": ORIGIN}) as client:
        assert client.post("/api/socket-ticket").status_code == 401
        username = f"ci-{uuid4().hex}"
        password = issue_account(username, "user")
        client.post("/api/login", json={"username": username, "password": password}).raise_for_status()
        assert client.post("/api/socket-ticket", headers={"Origin": "https://example.net"}).status_code == 403

        response = client.post("/api/socket-ticket").raise_for_status()
        assert response.headers["Cache-Control"] == "no-store"
        ticket = response.json()["ticket"]
        assert watch(ticket) == "done"
        assert watch(ticket) == "error"

        ticket = client.post("/api/socket-ticket").raise_for_status().json()["ticket"]
        client.post("/api/logout").raise_for_status()
        assert watch(ticket) == "error"


if __name__ == "__main__":
    main()
