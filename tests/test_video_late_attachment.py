"""Deterministic regression for successful media text preceding a late video.

Run directly. --probe PATH prints the same fixture outcomes for any engine source.
No account, network, browser, sleeps, or third-party test framework is required.
"""
import ast
import json
from pathlib import Path
import re
import sys
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]


def load_waiter(path):
    tree = ast.parse(Path(path).read_text(encoding="utf-8"))
    engine = next(n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == "MuseEngine")
    names = {"_wait_attachment", "_clean_model_text", "_media_refusal_text", "_media_status_pending",
             "_media_text_error", "_media_reply_code"}
    methods = [n for n in engine.body if isinstance(n, ast.FunctionDef) and n.name in names]
    errors = [n for n in tree.body if isinstance(n, ast.ClassDef)
              and n.name in {"MuseGenerationError", "MuseModelRefusalError"}]
    module = ast.Module(body=[
        *errors,
        ast.ClassDef(name="Waiter", bases=[], keywords=[], body=methods, decorator_list=[]),
    ], type_ignores=[])
    scope = {"re": re, "json": json}
    exec(compile(ast.fix_missing_locations(module), str(path), "exec"), scope)
    return scope


def scenario(source, text, ready_at=25, timeout=90, later_text=None, stop_until=0, cover=False, expect="video"):
    scope = load_waiter(source)
    clock = SimpleNamespace(now=0.0)
    def sleep(seconds):
        clock.now += seconds
    scope["time"] = SimpleNamespace(time=lambda: clock.now, sleep=sleep)
    waiter = scope["Waiter"]()
    def state(_script):
        current = later_text[1] if later_text and clock.now >= later_text[0] else text
        return json.dumps({"cnt": 1, "txt": current, "tail": current,
                           "stop": clock.now < stop_until, "path": "/thread/fixture"})
    waiter.page = SimpleNamespace(js=state)
    waiter._scroll_bottom = lambda: None
    def attachments():
        if ready_at is not None and clock.now >= ready_at:
            if expect == "image":
                return [{"tid": "hatch-chat-attachment-presentation-image", "src": "blob:result",
                         "w": 1024, "h": 1024}]
            return [{"tid": "hatch-chat-attachment-presentation-video", "src": "blob:result",
                     "vSrc": "blob:result", "hasVideo": True, "w": 720, "h": 1280}]
        if cover:
            return [{"tid": "hatch-chat-attachment-presentation-video", "src": "blob:cover",
                     "vSrc": "", "hasVideo": False, "w": 720, "h": 1280}]
        return []
    waiter.attachments = attachments
    try:
        result = waiter._wait_attachment("", timeout, expect)
        outcome = "timeout"
        if result and (expect == "image" or result.get("vSrc")):
            outcome = expect
        return {"outcome": outcome, "elapsed": round(clock.now, 1)}
    except scope["MuseGenerationError"] as exc:
        return {"outcome": type(exc).__name__, "elapsed": round(clock.now, 1), "error": str(exc),
                "code": getattr(exc, "code", None)}


def cases(source):
    cn = "视频已生成，规格正好：720x1280 竖屏、时长 6 秒。 Video not found"
    en = "The video has been generated successfully. Video not found"
    result = {}
    for label, text in (("cn_claim", cn), ("cn_ready", "视频生成好了，时长6秒。"),
                        ("cn_short", "已生成，等待附件加载。"),
                        ("en_claim", en), ("en_ready", "Your video is ready."),
                        ("verified_report", "verified generated artifact")):
        for delay in (15, 30, 60):
            result[f"{label}_{delay}"] = scenario(source, text, ready_at=delay)
    result["claim_no_attachment"] = scenario(source, cn, ready_at=None, timeout=45)
    result["claim_only_cover"] = scenario(source, cn, ready_at=None, timeout=45, cover=True)
    result["stop_lifecycle"] = scenario(source, cn, ready_at=30, stop_until=20)
    for label, text in (
        ("vi_processing", "Video đang được tạo, vui lòng đợi."),
        ("vi_rendering", "Đang kết xuất video theo ảnh vừa tải lên."),
        ("en_processing", "Your video is being generated."),
        ("en_rendering", "Rendering your video now."),
        ("zh_processing", "视频生成中，请稍候。"),
    ):
        result[label] = scenario(source, text, ready_at=60)
    refusal = "视频没生成成功：你这个账号所在的国家/地区目前不支持视频生成。"
    result["explicit_refusal"] = scenario(source, refusal)
    result["claim_then_refusal"] = scenario(source, cn, later_text=(12, refusal))
    result["image_approval_reply"] = scenario(
        source, "Phương án tạo ảnh, bạn duyệt giúp mình nhé: 1 ảnh con mèo", ready_at=None, expect="image")
    result["image_account_check_reply"] = scenario(
        source, "Please confirm your account region.", ready_at=None, expect="image")
    offer = "Em tạo 1 ảnh meme mèo 1:1 thay thế nhé?\nTạo ảnh meme mèo 1:1 thay thế"
    result["image_alternative_offer"] = scenario(source, offer, ready_at=None, expect="image")
    result["image_arrives_during_offer"] = scenario(source, offer, ready_at=20, stop_until=22, expect="image")
    result["vi_claim_then_attachment"] = scenario(
        source, "Ảnh đã tạo xong, tệp đang tải.", ready_at=20, expect="image")
    result["image_refs_not_seen"] = scenario(
        source, "Muse chưa thể tạo vì lượt này không có ảnh nào đính kèm.", ready_at=None, expect="image")
    result["vi_video_unavailable"] = scenario(
        source, "Tính năng tạo video không khả dụng cho tài khoản này ở quốc gia/khu vực hiện tại.")
    result["image_offer_other_direction"] = scenario(
        source, "Em có thể làm lại theo hướng khác mà vẫn giữ được ý chính.", ready_at=None, expect="image")
    for label, text in (
        ("negated_cn", "视频没有生成成功，请重新尝试。"),
        ("negated_en", "The video has not been generated successfully. Please try again."),
        ("negated_contraction", "Your video hasn't been generated. Please try again."),
        ("negated_could_not", "The video could not be generated."),
        ("negated_couldnt", "The video couldn't be generated."),
        ("negated_none", "No video has been generated."),
        ("claim_then_upload_failed", "The video was generated, but the upload failed."),
        ("failed_after_claim", "视频已生成，但随后处理失败，无法提供视频。"),
        ("vi_video_refused", "Không thể tạo video từ yêu cầu này."),
        ("vi_video_failed", "Video đã tạo nhưng xử lý thất bại."),
    ):
        result[label] = scenario(source, text)
    return result


def main():
    if len(sys.argv) == 3 and sys.argv[1] == "--probe":
        print(json.dumps(cases(sys.argv[2]), ensure_ascii=False, sort_keys=True))
        return
    source = ROOT / "engine.py"
    result = cases(source)
    for name, item in result.items():
        if name.startswith(("cn_claim_", "cn_ready_", "cn_short_", "en_claim_", "en_ready_", "verified_report_")):
            assert item["outcome"] == "video", (name, item)
            assert item["elapsed"] >= int(name.rsplit("_", 1)[1]), (name, item)
        elif name in ("claim_no_attachment", "claim_only_cover"):
            assert item["outcome"] == "timeout" and 45 <= item["elapsed"] < 46, (name, item)
        elif name == "stop_lifecycle":
            assert item["outcome"] == "video" and item["elapsed"] >= 30, (name, item)
        elif name.endswith(("_processing", "_rendering")):
            assert item["outcome"] == "video" and item["elapsed"] >= 60, (name, item)
        elif name in ("image_arrives_during_offer", "vi_claim_then_attachment"):
            assert item["outcome"] == "image" and item["elapsed"] >= 20, (name, item)
        else:
            assert item["outcome"] == "MuseModelRefusalError", (name, item)
            assert item["elapsed"] < 25, (name, item)
            if name == "image_approval_reply":
                assert "Muse đã gửi phương án chờ duyệt" in item["error"], item
                assert "1 ảnh con mèo" in item["error"], item
            if name == "image_alternative_offer":
                assert item["code"] == "MUSE_CONFIRMATION_REQUIRED", item
                assert "phương án chờ duyệt" in item["error"] and "ảnh meme mèo 1:1" in item["error"], item
            if name == "image_account_check_reply":
                assert "Muse chỉ trả văn bản" in item["error"], item
            if name == "image_refs_not_seen":
                assert item["code"] == "MUSE_REFERENCES_NOT_SEEN", item
            if name == "vi_video_unavailable":
                assert item["code"] == "MUSE_VIDEO_UNAVAILABLE", item
            if name == "image_offer_other_direction":
                assert item["code"] == "MUSE_CONFIRMATION_REQUIRED", item
    print(json.dumps(result, ensure_ascii=False, sort_keys=True))
    print(f"PASS: {len(result)} late-video, deadline, cover and refusal cases")


if __name__ == "__main__":
    main()
