import pytest

from subpipe.config import TargetConfig


@pytest.mark.parametrize(
    ("w", "h", "mode"),
    [
        (3840, 2160, "pad"),   # 16:9 yatay: kırpma genişliğin %32'sini bırakırdı
        (1920, 1080, "pad"),
        (1080, 1080, "pad"),   # kare: %56
        (1440, 1920, "crop"),  # 3:4 telefon: %75
        (1080, 1920, "crop"),  # zaten 9:16
        (720, 1600, "crop"),   # 9:20, hedeften dar
    ],
)
def test_auto_resolve(w, h, mode):
    assert TargetConfig(mode="auto").resolve(w, h).mode == mode


def test_explicit_mode_is_untouched():
    t = TargetConfig(mode="crop")
    assert t.resolve(3840, 2160) is t


def test_resolved_dims_are_target():
    t = TargetConfig(mode="auto").resolve(3840, 2160)
    assert t.dims(3840, 2160) == (1080, 1920)
    assert "pad=" in t.filter_chain()
