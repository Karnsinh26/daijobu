"""Running on a server in the internet (Render)."""
import asyncio
from pathlib import Path

from fastapi.testclient import TestClient

from app import outcall, server
from scripts import copy_keys


def test_health_and_address(monkeypatch):
    with TestClient(server.app) as c:
        assert c.get("/health").json() == {"ok": True} and c.head("/health").status_code == 200
    monkeypatch.delenv("PUBLIC_HOST", raising=False)
    monkeypatch.setenv("RENDER_EXTERNAL_HOSTNAME", "daijobu.example.com")
    assert outcall.public_host() == "daijobu.example.com"
    assert 'wss://daijobu.example.com/ws' in TestClient(server.app).post("/twiml").text


def test_keep_awake_survives_errors(monkeypatch):
    seen = []
    def fail(url, timeout): seen.append(url); raise OSError("offline")
    monkeypatch.setattr(server.urllib.request, "urlopen", fail)
    async def run():
        t = asyncio.create_task(server.keep_awake("https://x", every=0))
        while len(seen) < 3:
            await asyncio.sleep(0.01)
        t.cancel()
    asyncio.run(run())
    assert seen[0] == "https://x/health"


def test_no_secret_in_the_setup_file_and_plan_is_free():
    text = Path("render.yaml").read_text()
    assert "plan: free" in text
    for k in copy_keys.KEYS:
        assert f"key: {k}\n        sync: false" in text


def test_copy_keys_shows_nothing_secret(tmp_path, capsys):
    env = tmp_path / ".env"
    env.write_text("".join(f"{k}=secret{i}\n" for i, k in enumerate(copy_keys.KEYS)))
    copied, asked = [], []
    copy_keys.main(env, copied.append, asked.append)
    assert copied == [*(f"secret{i}" for i in range(5)), ""] and "secret" not in capsys.readouterr().out + "".join(asked)
