from klipper import core


def test_release_frees_models(monkeypatch):
    import requests
    sent = []
    monkeypatch.setattr(requests, "post", lambda url, **kw: sent.append((url, kw["json"])))
    core._models["small"] = object()
    core.release({"ollama_url": "http://127.0.0.1:11434", "ollama_model": "m"})
    assert not core._models
    assert sent == [("http://127.0.0.1:11434/api/generate", {"model": "m", "keep_alive": 0})]


def test_update_check_without_network(monkeypatch):
    import requests, time
    from klipper import server
    calls = []

    def boom(*a, **k):
        calls.append(1)
        raise requests.exceptions.SSLError("EOF")

    monkeypatch.setattr(requests, "get", boom)
    monkeypatch.setattr(time, "sleep", lambda s: None)
    try:
        server.check_update("a/b")
    except ValueError as e:
        assert "Нет связи с GitHub" in str(e)
    else:
        raise AssertionError("нет ошибки")
    assert len(calls) == 3
