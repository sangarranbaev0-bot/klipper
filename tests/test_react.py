from klipper import chat, core


def test_chat_window_and_layout(tmp_path):
    ass = core.chat_ass([[-3, "ann", "#ff0000", "привет {\\b1}"], [2, "bob", "", "АХАХ"], [2.1, "cat", "", ")"]], 8, "Arial")
    assert "ann: " in ass and "bob: " in ass and "\\1c&H0000ff&" in ass and "{\\b1}" not in ass
    assert core.chat_ass([], 8, "Arial") == ""
    p = tmp_path / "c.json"
    p.write_text('{"comments":[{"content_offset_seconds":5,"commenter":{"display_name":"A"},"message":{"body":"hi","user_color":"#123456"}}]}', encoding="utf8")
    got = []
    assert chat.load_json(str(p), got) == [5.0] and got == [[5.0, "A", "#123456", "hi"]]
    for name in ("react+facecam", "react", "dual"):
        graph = core.layout_graph({**core.DEFAULTS, "layout": name})
        out = str(tmp_path / f"{name}.png")
        r = core._run(["-f", "lavfi", "-i", "testsrc2=s=640x360:d=0.1", "-filter_complex", graph, "-frames:v", "1", "-y", out])
        assert r.returncode == 0, r.stderr[-300:]
