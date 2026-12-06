"""Huobao compact video prompts must bypass the generic Muse chat wrapper."""
import os
import sys
import tempfile
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


def run():
    import app

    brief = "Tham chiếu: ô 1: Lan; ô 2: Minh; ô 3: Bé Bông; ô 4: Bàn ăn.\nDiễn biến: Lan đưa bánh mì cho gia đình."
    req = app.VideoRequest(
        prompt="HUOBAO_MUSE_COMPACT_V1\n" + brief,
        images=["reference-sheet.png"],
        aspect_ratio="9:16", duration=11, resolution="740",
    )
    for lang in ("vi", "zh", "en"):
        actual = app.build_video_prompt(req, language=lang)
        assert "HUOBAO_MUSE_COMPACT_V1" not in actual
        assert brief in actual
        assert "9:16" in actual and "11 giây" in actual and "740" in actual
        assert "Dùng đúng ảnh vừa tải lên làm khung hình mở đầu" not in actual
        assert "Dùng chức năng tạo video của Muse" not in actual
        assert "Tệp đính kèm số 1" not in actual
        assert "Tạo video chỉ từ các tệp" not in actual

    production = app.VideoRequest(prompt="HUOBAO_MUSE_PRODUCTION_V1\n" + brief, images=["reference-sheet.png"], aspect_ratio="9:16", duration=11, resolution="740")
    for lang in ("vi", "zh", "en"):
        assert app.build_video_prompt(production, language=lang) == brief

    generic = app.VideoRequest(prompt="Cảnh bếp sáng", images=["reference.png"], duration=11)
    generic_result = app.build_video_prompt(generic, language="vi")
    assert "Dùng đúng ảnh vừa tải lên làm khung hình mở đầu" in generic_result
    assert "Dùng chức năng tạo video của Muse" in generic_result
    print("PASS: Huobao compact-only, other Muse clients unchanged")


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {
        "MUSE2API_HOME": tmp, "MUSE2API_PROFILE_ROOT": tmp,
        "MUSE2API_KEY": "test-key",
    }):
        run()
