"""视觉工具图片路径解析回归：模型常只给文件名，实际落在粘贴/拓扑截图目录。"""
from __future__ import annotations

import pytest

from core import vision


def test_resolve_image_path_prefers_existing_path_then_pasted_and_topology_dirs(tmp_path, monkeypatch):
    pasted = tmp_path / "pasted_images"
    topology = tmp_path / "topology_images"
    other = tmp_path / "other"
    for directory in (pasted, topology, other):
        directory.mkdir()
    pasted_img = pasted / "paste-a.png"
    pasted_img.write_bytes(b"x")
    topo_img = topology / "topo-b.png"
    topo_img.write_bytes(b"x")
    direct = other / "direct.png"
    direct.write_bytes(b"x")

    monkeypatch.setattr(vision, "PASTED_DIR", pasted)
    monkeypatch.setattr(vision, "TOPOLOGY_IMAGE_DIR", topology)

    assert vision.resolve_image_path(str(direct)) == direct
    assert vision.resolve_image_path("paste-a.png") == pasted_img
    assert vision.resolve_image_path("topo-b.png") == topo_img
    missing = vision.resolve_image_path("missing.png")
    assert missing == vision.Path("missing.png")


def test_describe_image_resolves_bare_pasted_filename(tmp_path, monkeypatch):
    pasted = tmp_path / "pasted_images"
    pasted.mkdir()
    img = pasted / "paste-123.png"
    img.write_bytes(b"x")
    monkeypatch.setattr(vision, "PASTED_DIR", pasted)

    seen: dict[str, str] = {}

    def fake_encode(path, max_side=vision.MAX_SIDE, quality=vision.JPEG_QUALITY):
        seen["path"] = str(path)
        return "data:image/png;base64,AA==", {"path": str(path)}

    class FakeResult:
        content = "拓扑识读结论"

    def fake_stream_chat(messages, **kwargs):
        return FakeResult()

    monkeypatch.setattr(vision, "encode_image_data_uri", fake_encode)
    import core.llm_client as llm_client

    monkeypatch.setattr(llm_client, "stream_chat", fake_stream_chat)

    class FakeProvider:
        name = "local"
        model = "vision"
        supports_vision = True
        base_url = "http://127.0.0.1:8080"

    assert vision.describe_image("paste-123.png", provider=FakeProvider()) == "拓扑识读结论"
    assert seen["path"] == str(img)
