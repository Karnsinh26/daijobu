"""Daijobu calls the customer (scripts/call_me.py)."""
import json
import pytest
from fastapi.testclient import TestClient
from app import server
from scripts.call_me import clean


@pytest.mark.parametrize("typed,want", [("+91 98765 43210", "+919876543210"), ("9876543210", "+919876543210"), ("+15550009999", None), ("+91123", None), ("+9779812345678", None), ("", None)])
def test_only_indian_mobiles(typed, want):
    assert clean(typed) == want


@pytest.mark.parametrize("direction,want", [("inbound", "+15550001111"), ("outbound-api", "+15550009999"), (None, "+15550001111")])
def test_the_customer_is_the_other_side(monkeypatch, direction, want):
    seen = []

    class Who:
        def __init__(self, book, caller="", **k): seen.append(caller)
    monkeypatch.setattr(server, "Agent", Who)
    with TestClient(server.app).websocket_connect("/ws") as ws:
        ws.send_text(json.dumps({"type": "setup", "from": "+15550001111", "to": "+15550009999", **({"direction": direction} if direction else {})}))
        ws.close()
    assert seen == [want]
