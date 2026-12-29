import json, time

from klipper import publish, watcher


def test_publish_text_then_delete_later(tmp_path, monkeypatch):
    monkeypatch.setattr(watcher, "STATE", tmp_path / "state.json")
    out = tmp_path / "out"; (out / "_отрезки").mkdir(parents=True)
    clip, part = out / "a.mp4", out / "_отрезки" / "v.10.mp4"
    keep = out / "b.mp4"
    for f in (clip, part, keep, out / "a.jpg"):
        f.write_bytes(b"x")
    (out / "a.klipper.json").write_text(json.dumps({"source": str(part)}), "utf8")
    sent = []
    monkeypatch.setattr(publish, "publish_one", lambda cfg, p: sent.append(p))
    watcher.save({"seen": {}, "live": {}, "plan": [
        {"id": "1", "file": str(clip), "target": "youtube", "when": "2000-01-01T00:00:00", "done": False},
        {"id": "2", "file": str(keep), "target": "youtube", "when": "2999-01-01T00:00:00", "done": False}]})
    watcher.Watcher(dict, None, lambda s: None).publish_due({})
    assert [p["id"] for p in sent] == ["1"]
    assert watcher.cleanup({"delete_days": 3}, [out]) == [] and clip.exists()  # ещё рано
    assert watcher.cleanup({"delete_days": 0}, [out], time.time() + 10 ** 7) == []
    assert watcher.cleanup({"delete_days": 3}, [out], time.time() + 4 * 86400) == [str(clip)]
    assert not clip.exists() and not part.exists() and not (out / "a.jpg").exists() and keep.exists()


def test_post_text():
    assert watcher.post_text({"title": "Момент", "tags": ["#стрим", "клип"]}) == "Момент\n\n#стрим #клип"
    assert watcher.post_text({}) == "#shorts"


def test_unpublished_list(tmp_path, monkeypatch):
    monkeypatch.setattr(watcher, "STATE", tmp_path / "state.json")
    a, b = tmp_path / "a.mp4", tmp_path / "b.mp4"
    a.write_bytes(b"x"); b.write_bytes(b"x")
    watcher.made_add([{"file": str(a), "title": "А"}, {"file": str(b)}, {"file": str(tmp_path / "gone.mp4")}])
    st = watcher.load()
    st["plan"] = [{"file": str(b), "done": True, "when": "2000-01-01T00:00:00"},
                  {"file": str(a), "done": False, "when": "2030-01-01T10:00:00"}]
    assert [(c["rel"], c["when"]) for c in watcher.unpublished(st, tmp_path)] == [("a.mp4", "2030-01-01T10:00:00")]


def test_import_old_clips(tmp_path, monkeypatch):
    monkeypatch.setattr(watcher, "STATE", tmp_path / "state.json")
    (tmp_path / "old.mp4").write_bytes(b"x")
    (tmp_path / "old.klipper.json").write_text(json.dumps({"title": "Старый", "tags": ["#a"]}), "utf8")
    watcher.made_import(tmp_path)
    watcher.made_import(tmp_path)
    assert [c["title"] for c in watcher.unpublished(watcher.load(), tmp_path)] == ["Старый"]


def test_future_youtube_goes_up_at_once_with_publish_time(tmp_path, monkeypatch):
    import datetime as dt
    monkeypatch.setattr(watcher, "STATE", tmp_path / "state.json")
    when = (dt.datetime.now() + dt.timedelta(days=1)).replace(microsecond=0).isoformat()
    item = {"file": "a.mp4", "target": "youtube", "when": when, "done": False, "id": "x", "privacy": "public"}
    assert publish.ahead({}, item) and not publish.ahead({}, {**item, "privacy": "private"})
    assert not publish.ahead({}, {**item, "target": "telegram"})
    st = watcher.load()
    st["plan"], st["trash"] = [item], {}
    watcher.save(st)
    sent = []
    monkeypatch.setattr(publish, "publish_one", lambda cfg, p: sent.append(p) or "VID")
    watcher.Watcher(lambda: {}, None, lambda s: None).publish_due({})
    st = watcher.load()
    assert len(sent) == 1 and st["plan"] == []
    assert st["trash"]["a.mp4"] == dt.datetime.fromisoformat(when).timestamp()


def test_profile_autopilot_upload_keeps_schedule(monkeypatch):
    """Автопилот по связке: в плане нет своего «кто увидит», время выхода всё равно должно уйти в YouTube."""
    seen = []
    monkeypatch.setattr(publish, "yt_ok", lambda n: True)
    monkeypatch.setattr(publish, "google_client_path", lambda x: "s.json")
    monkeypatch.setattr(publish, "yt_upload", lambda *a: seen.append(a) or "VID")
    cfg = {"profiles": [{"id": "p", "yt_privacy": "public"}]}
    publish.publish_one(cfg, {"file": "a.mp4", "target": "youtube", "profile": "p", "when": "2999-01-01T12:00:00"})
    assert seen[0][-1].startswith("2999-01-01T") and seen[0][-1].endswith("Z")


def test_unpublished_clips_and_leftovers_expire(tmp_path, monkeypatch):
    import os
    monkeypatch.setattr(watcher, "STATE", tmp_path / "state.json")
    out = tmp_path / "out"; out.mkdir()
    old, waiting, part = out / "a.mp4", out / "b.mp4", out / "v.mp4.part"
    for f in (old, waiting, part):
        f.write_bytes(b"x")
    watcher.save({"seen": {}, "live": {}, "made": [{"file": str(old)}, {"file": str(waiting)}], "plan": [
        {"id": "1", "file": str(waiting), "target": "youtube", "when": "2999-01-01T00:00:00", "done": False}]})
    assert watcher.cleanup({"keep_days": 7}, [out]) == [] and old.exists() and part.exists()
    assert watcher.cleanup({"keep_days": 7}, [out], time.time() + 8 * 86400) == [str(old)]
    assert not old.exists() and not part.exists() and waiting.exists()


def test_drop_temps(tmp_path):
    from klipper import core
    d = tmp_path / "_отрезки"; d.mkdir()
    (d / "v.mp4").write_bytes(b"x")
    core.drop_temps([str(d / "v.mp4"), str(tmp_path / "gone.mp4")])
    assert not d.exists()


def test_no_internet_keeps_clip_in_plan(tmp_path, monkeypatch):
    monkeypatch.setattr(watcher, "STATE", tmp_path / "state.json")
    errors = [RuntimeError("Unable to find the server at youtube.googleapis.com"), None]

    def send(cfg, p):
        if e := errors.pop(0):
            raise e

    monkeypatch.setattr(publish, "publish_one", send)
    watcher.save({"seen": {}, "live": {}, "plan": [
        {"id": "1", "file": "a.mp4", "target": "youtube", "when": "2000-01-01T00:00:00", "done": False}]})
    w = watcher.Watcher(dict, None, lambda s: None)
    w.publish_due({})
    p = watcher.load()["plan"][0]
    assert not p["done"] and "error" not in p and p["wait"]
    w.publish_due({})  # связь вернулась
    p = watcher.load()["plan"][0]
    assert p["done"] and "wait" not in p


def test_handshake_timeout_is_retried():
    from klipper import core
    assert core.NO_DNS.search("_ssl.c:993: The handshake operation timed out")
    assert not core.NO_DNS.search("The read operation timed out")  # ролик мог уже дойти: не повторяем
