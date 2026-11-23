"""A face delete that arrives while a fetch is in flight must win."""
import asyncio

import gateway, inference


def test_delete_during_fetch_discards_embeddings(tmp_path, monkeypatch):
    monkeypatch.setattr(inference, "EMBEDDINGS_FILE", tmp_path / "emb.json")
    monkeypatch.setattr(inference, "embed", lambda _p: [1.0, 0.0])
    release = asyncio.Event()

    class Resp:
        def raise_for_status(self): return self
        def json(self): return {"photos": ["x"]}

    class Client:
        def __init__(self, **_): pass
        async def __aenter__(self): return self
        async def __aexit__(self, *_): pass
        async def get(self, _url):
            await release.wait()
            return Resp()
    monkeypatch.setattr(gateway.httpx, "AsyncClient", Client)

    async def go():
        g, sent = gateway.Gateway(), []

        async def pub(topic, payload, **_): sent.append(payload)
        monkeypatch.setattr(g, "pub", pub)
        cmd = {"request_id": "r", "user_id": 7}
        t = f"{gateway.T}/enroll/cmd"
        await g.on_message(t, {**cmd, "cmd": "fetch", "url": "u"})
        await asyncio.sleep(0)                     # fetch is now waiting on the download
        await g.on_message(t, {**cmd, "cmd": "delete"})
        release.set()
        await asyncio.sleep(0.05)
        return g, sent
    g, sent = asyncio.run(go())
    assert 7 not in g.known
    assert sent[-1]["state"] == "failed" and sent[-1]["reason"] == "deleted"
