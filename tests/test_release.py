from klipper import core


def test_release_frees_models(monkeypatch):
    import requests
    sent = []
    monkeypatch.setattr(requests, "post", lambda url, **kw: sent.append((url, kw["json"])))
    core._models["small"] = object()
    core.release({"ollama_url": "http://127.0.0.1:11434", "ollama_model": "m"})
    assert not core._models
    assert sent == [("http://127.0.0.1:11434/api/generate", {"model": "m", "keep_alive": 0})]
