from klipper import watcher


def test_cut_while_live_then_only_the_rest():
    st, ch = {"seen": {}, "live": {}}, "twitch.tv/x"
    on = [True]
    dur = [600]
    poll = lambda t: watcher.poll([ch], st, now=lambda: t, live=lambda u: on[0],
                                  lst=lambda u, tab: [("v1", "U", dur[0])], cut=True)
    assert poll(0) == []                       # 9 минут записи: рано
    dur[0] = 1200
    assert poll(1000) == [(ch, "U", "v1")]
    assert st["live"][ch].pop("part") == [0, 1140]
    st["live"][ch]["pos"] = 1140               # кусок порезан
    on[0], dur[0] = False, 2000
    assert poll(2000) == []                    # эфир кончился, ждём
    assert poll(2400) == [(ch, "U", "v1")]
    assert st["live"][ch]["part"] == [1140, 2000]
