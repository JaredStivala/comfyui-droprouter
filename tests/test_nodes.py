"""Run with ComfyUI's Python: ``COMFYUI_PATH=/path/to/ComfyUI python -m pytest tests``."""

import base64
import importlib.util
import io
import json
import os
import sys
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, os.environ.get("COMFYUI_PATH", str(ROOT.parents[1])))
sys.argv = [sys.argv[0], "--cpu"]  # ComfyUI reads the command line when it is imported.

import torch
from PIL import Image

spec = importlib.util.spec_from_file_location("droprouter_nodes", ROOT / "__init__.py", submodule_search_locations=[str(ROOT)])
package = importlib.util.module_from_spec(spec)
sys.modules["droprouter_nodes"] = package
spec.loader.exec_module(package)
client, nodes = package.nodes.client, package.nodes
N = package.NODE_CLASS_MAPPINGS


def media(model, kind, needs=(), **more):
    caps = {"required_media": list(needs), "shape_mode": "selectable", "aspect_ratios": ["1:1", "16:9"]}
    return {"id": model, "type": kind, "pricing": {"usd": 0.02}, "capabilities": caps, **more}


def chat(model, *kinds):
    return {"id": model, "type": "chat", "pricing": {}, "capabilities": {
        "endpoints": {"/v1/messages": {"input_modalities": ["text", *kinds], "max_output_tokens": 1000}}}}


LIST = {"data": [
    media("paint", "image"), media("paint-vector", "image"), media("edit", "image", ["image"]),
    media("film", "video", durations=[5, 8]), media("animate", "video", ["image"], durations=[4]),
    media("frames", "video", ["image", "end_image"], durations=[5]),
    media("lips", "video", ["source_video", "source_audio"], durations=[6]),
    chat("sees", "image"), chat("reads"),
]}

buffer = io.BytesIO()
Image.new("RGB", (4, 2), (255, 0, 0)).save(buffer, "PNG")
PNG = buffer.getvalue()


@pytest.fixture
def api(monkeypatch):
    """A local stand-in for DropRouter. ``replies`` maps a path to a list of (status, body) answers."""
    seen, replies = [], {"/v1/models": [(200, LIST)], "/v1/inputs": [(200, {"url": "https://droprouter.com/v1/inputs/x.png"})],
                         "/v1/jobs/j/file": [(200, PNG)]}

    class Handler(BaseHTTPRequestHandler):
        def answer(self):
            body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
            is_json = self.headers.get("Content-Type") == "application/json"
            seen.append((self.path, self.headers.get("Authorization"), json.loads(body) if is_json else body))
            queue = replies[self.path]
            status, data = queue.pop(0) if len(queue) > 1 else queue[0]
            data = data if isinstance(data, bytes) else json.dumps(data).encode()
            self.send_response(status)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        do_GET = do_POST = answer

        def log_message(self, *args):
            pass

    server = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    monkeypatch.setattr(client, "ORIGIN", f"http://127.0.0.1:{server.server_port}")
    monkeypatch.setattr(client, "POLL_SECONDS", 0)
    monkeypatch.setattr(client, "_list", {"models": {}, "next": 0.0})
    monkeypatch.setenv("DROPROUTER_API_KEY", "test-key")
    server.seen, server.replies = seen, replies
    yield server
    server.shutdown()


def sent(api, path):
    return [body for p, _, body in api.seen if p == path]


def test_menus_hold_only_models_the_node_can_run(api):
    def names(node):
        return N[node].INPUT_TYPES()["required"]["model"][0]

    assert names("DropRouterImage") == ["paint"]
    assert names("DropRouterEditImage") == ["edit"]
    assert names("DropRouterVideo") == ["film"]
    assert names("DropRouterImageToVideo") == ["animate", "frames"]
    assert names("DropRouterText") == ["reads", "sees"]
    assert api.seen == [("/v1/models", None, b"")]  # Read once, without the key.


def test_menus_still_load_offline(api):
    api.replies["/v1/models"] = [(503, {})]
    for node in N.values():
        assert len(node.INPUT_TYPES()["required"]["model"][0]) == 1


def test_image_from_a_job(api):
    api.replies["/v1/generate"] = [(202, {"id": "j", "status": "queued", "poll_url": "/v1/jobs/j"})]
    api.replies["/v1/jobs/j"] = [(200, {"status": "pending"}), (502, {}), (200, {"status": "succeeded", "url": "/v1/jobs/j/file"})]
    (image,) = N["DropRouterImage"]().run("paint", "a cat", "16:9", 0.0, 1)
    assert image.shape == (1, 2, 4, 3) and image[0, 0, 0].tolist() == [1, 0, 0]
    assert sent(api, "/v1/generate") == [{"model": "paint", "prompt": "a cat", "max_unit_usd": 0.02, "aspect_ratio": "16:9"}]
    assert len(sent(api, "/v1/jobs/j")) == 3
    assert {key for path, key, _ in api.seen if path != "/v1/models"} == {"Bearer test-key"}


def test_image_in_the_answer(api):
    api.replies["/v1/generate"] = [(200, {"data": [{"b64_json": base64.b64encode(PNG).decode()}]})]
    (image,) = N["DropRouterImage"]().run("paint", "a cat", "auto", 0.5, 1)
    assert image.shape == (1, 2, 4, 3)
    assert sent(api, "/v1/generate")[0]["max_unit_usd"] == 0.5


def test_edit_uploads_the_image(api):
    api.replies["/v1/generate"] = [(200, {"status": "succeeded", "url": "/v1/jobs/j/file"})]
    N["DropRouterEditImage"]().run(torch.ones(1, 3, 3, 3), "edit", "blue", "auto", 0.0, 1)
    assert sent(api, "/v1/inputs")[0].startswith(b"\x89PNG")
    assert sent(api, "/v1/generate")[0]["image"] == "https://droprouter.com/v1/inputs/x.png"


def test_video_uses_the_shortest_clip_by_default(api):
    api.replies["/v1/generate"] = [(200, {"status": "succeeded", "url": "/v1/jobs/j/file"})]
    N["DropRouterVideo"]().run("film", "rain", 0, 0.0, 1)
    N["DropRouterImageToVideo"]().run(torch.ones(1, 3, 3, 3), "frames", "rain", 5, 0.0, 1, end_image=torch.zeros(1, 3, 3, 3))
    first, second = sent(api, "/v1/generate")
    assert first["seconds"] == 5
    assert {"image", "end_image"} <= second.keys()


def test_text_with_an_image(api):
    api.replies["/v1/messages"] = [(200, {"content": [{"type": "thinking", "thinking": "hm"}, {"type": "text", "text": "A cat"}]})]
    assert N["DropRouterText"]().run("sees", "What is it?", "Be brief", 4096, 1, torch.ones(1, 3, 3, 3)) == ("A cat",)
    (body,) = sent(api, "/v1/messages")
    assert body["max_tokens"] == 1000 and body["system"] == "Be brief"
    assert [block["type"] for block in body["messages"][0]["content"]] == ["image", "text"]


@pytest.mark.parametrize("node, inputs, message", [
    ("DropRouterImage", ("gone", "a", "auto", 0.0, 1), "not on DropRouter now"),
    ("DropRouterImage", ("paint", " ", "auto", 0.0, 1), "Write a prompt"),
    ("DropRouterImage", ("paint", "a", "2:1", 0.0, 1), "It offers: auto, 1:1, 16:9"),
    ("DropRouterVideo", ("film", "a", 6, 0.0, 1), "clips of 5, 8 seconds"),
    ("DropRouterImageToVideo", (torch.ones(1, 3, 3, 3), "frames", "a", 5, 0.0, 1), "needs end_image"),
    ("DropRouterImageToVideo", (torch.ones(1, 3, 3, 3), "animate", "a", 4, 0.0, 1, torch.ones(1, 3, 3, 3)), "does not use end_image"),
    ("DropRouterText", ("reads", "a", "", 10, 1, torch.ones(1, 3, 3, 3)), "can't see images"),
])
def test_mistakes_stop_before_anything_is_sent(api, node, inputs, message):
    with pytest.raises(client.DropRouterError, match=message):
        N[node]().run(*inputs)
    assert {path for path, _, _ in api.seen} <= {"/v1/models"}


@pytest.mark.parametrize("status", [401, 402, 409, 502])
def test_a_refused_request_is_never_repeated(api, status):
    api.replies["/v1/generate"] = [(status, {"error": {"message": "No."}})]
    with pytest.raises(client.DropRouterError, match=f"{status}: No."):
        N["DropRouterImage"]().run("paint", "a", "auto", 0.0, 1)
    assert len(sent(api, "/v1/generate")) == 1


def test_a_failed_job_is_reported(api):
    api.replies["/v1/generate"] = [(202, {"poll_url": "/v1/jobs/j"})]
    api.replies["/v1/jobs/j"] = [(200, {"status": "failed"})]
    with pytest.raises(client.DropRouterError, match="did not make a file"):
        N["DropRouterImage"]().run("paint", "a", "auto", 0.0, 1)


def test_the_key_comes_from_settings_when_the_environment_has_none(monkeypatch, tmp_path):
    import folder_paths

    monkeypatch.delenv("DROPROUTER_API_KEY", raising=False)
    monkeypatch.setattr(folder_paths, "get_user_directory", lambda: str(tmp_path))
    with pytest.raises(client.DropRouterError, match="Add a DropRouter API key"):
        client.api_key()
    (tmp_path / "default").mkdir()
    (tmp_path / "default" / "comfy.settings.json").write_text('{"DropRouter.ApiKey": " saved "}')
    assert client.api_key() == "saved"
