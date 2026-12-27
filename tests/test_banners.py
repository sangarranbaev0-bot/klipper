import shutil, subprocess
import pytest
from klipper import core, extras

FF = core.ffmpeg_exe()


def mk(args, out):
    r = subprocess.run([FF, "-hide_banner", "-loglevel", "error", *args, "-y", str(out)], capture_output=True, text=True)
    assert not r.returncode, r.stderr


def px(f, t, x, y):
    r = subprocess.run([FF, "-loglevel", "error", "-ss", str(t), "-i", str(f), "-frames:v", "1", "-vf",
                        f"format=rgb24,crop=1:1:{x}:{y}", "-f", "rawvideo", "-pix_fmt", "rgb24", "-"], capture_output=True)
    return tuple(r.stdout[:3])


@pytest.fixture(scope="module")
def src(tmp_path_factory):
    d = tmp_path_factory.mktemp("bn")
    mk(["-f", "lavfi", "-i", "color=c=blue:s=1080x1920:r=30:d=10", "-f", "lavfi", "-i", "sine=f=440:d=10", "-shortest",
        "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac"], d / "clip.mp4")
    mk(["-f", "lavfi", "-i", "color=c=red:s=640x360:r=30:d=3", "-f", "lavfi", "-i", "sine=f=880:d=3", "-shortest",
        "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac"], d / "ban.mp4")
    return d


def test_overlay_plays_once_between_times(src, tmp_path):
    c = tmp_path / "c.mp4"; shutil.copy(src / "clip.mp4", c)
    extras.apply_banners(str(c), [{"file": str(src / "ban.mp4"), "mode": "over", "at": 2, "until": 4, "size": 50, "pos": "center"}])
    assert abs(core.duration(str(c)) - 10) < .3          # длина клипа не меняется
    assert px(c, 1, 540, 960)[2] > 200                    # до баннера: синий
    assert px(c, 3, 540, 960)[0] > 200                    # во время: красный в центре
    assert px(c, 5, 540, 960)[2] > 200                    # после: снова синий


def test_stop_pauses_main_video_then_continues(src, tmp_path):
    c = tmp_path / "c.mp4"; shutil.copy(src / "clip.mp4", c)
    extras.apply_banners(str(c), [{"file": str(src / "ban.mp4"), "mode": "stop", "at": 4, "size": 80}])
    assert abs(core.duration(str(c)) - 13) < .4           # клип + 3 секунды баннера
    assert px(c, 2, 540, 960)[2] > 200                    # до паузы: основной
    assert px(c, 5, 540, 960)[0] > 200                    # пауза: баннер в центре
    assert px(c, 5, 5, 5)[2] > 200                        # вокруг баннера кадр не затемняется
    assert px(c, 8, 540, 960)[2] > 200                    # после баннера: основной продолжился


def test_image_banner_and_mix_keeps_audio(src, tmp_path):
    im = tmp_path / "i.png"; mk(["-f", "lavfi", "-i", "color=c=green:s=400x200", "-frames:v", "1"], im)
    c = tmp_path / "c.mp4"; shutil.copy(src / "clip.mp4", c)
    extras.apply_banners(str(c), [{"file": str(im), "mode": "over", "at": 1, "size": 40, "pos": "top", "dur": 2},
                                  {"file": str(src / "ban.mp4"), "mode": "stop", "at": 6, "size": 60}])
    assert abs(core.duration(str(c)) - 13) < .4 and extras.has_audio(str(c))
    assert px(c, 1.5, 540, 200)[1] > 100                  # картинка сверху


def test_missing_banner_file_is_clear_error(src, tmp_path):
    c = tmp_path / "c.mp4"; shutil.copy(src / "clip.mp4", c)
    with pytest.raises(FileNotFoundError):
        extras.apply_banners(str(c), [{"file": "/nope.mp4"}])


def test_background_removed(src, tmp_path):
    ban = tmp_path / "green.mp4"
    mk(["-f", "lavfi", "-i", "color=c=0x00FF00:s=640x360:r=30:d=3,drawbox=x=220:y=110:w=200:h=140:color=red:t=fill",
        "-c:v", "libx264", "-pix_fmt", "yuv420p"], ban)
    for bg, hidden in (("", True), ("green", True), ("auto", True)):  # зелёный фон убирается и без настройки
        c = tmp_path / f"c{bg or 'n'}.mp4"; shutil.copy(src / "clip.mp4", c)
        extras.apply_banners(str(c), [{"file": str(ban), "mode": "over", "at": 1, "size": 100, "pos": "center", "bg": bg}])
        corner = px(c, 2, 30, 700)                       # угол баннера, на нём зелёный фон
        assert (corner[2] > 200) == hidden and (corner[1] > 200) == (not hidden), (bg, corner)
        assert px(c, 2, 540, 960)[0] > 200               # красный квадрат остался


def test_loop_banner_repeats_until_end(src, tmp_path):
    c = tmp_path / "c.mp4"; shutil.copy(src / "clip.mp4", c)
    extras.apply_banners(str(c), [{"file": str(src / "ban.mp4"), "mode": "over", "loop": True, "size": 50, "pos": "center"}])
    assert abs(core.duration(str(c)) - 10) < .3
    for t in (1, 4, 7, 9):                                # баннер (3 с) повторяется на всей длине
        assert px(c, t, 540, 960)[0] > 200, t
