import cv2
import numpy as np
import pytest

from klipper import adfind


def test_brand_words_become_blur_areas():
    box = [[900, 40], [1100, 40], [1100, 90], [900, 90]]
    got = adfind.merge(adfind.rects([(box, "1XBET"), (box, "fonbet"), (box, "Nickname")]))
    assert len(got) == 1
    x, y, w, h = got[0]
    assert x < 900 / 1280 and x + w > 1100 / 1280 and y < 40 / 720 and y + h > 90 / 720


def test_reads_a_logo_on_a_real_frame():
    pytest.importorskip("rapidocr_onnxruntime")
    img = np.full((720, 1280, 3), 40, np.uint8)
    cv2.putText(img, "WINLINE", (900, 90), cv2.FONT_HERSHEY_DUPLEX, 2, (255, 255, 255), 4)
    assert adfind.rects(adfind._read(img))
