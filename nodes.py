"""Text, image and video nodes. Each model menu is DropRouter's live list."""

from __future__ import annotations

import time
from io import BytesIO

import comfy.model_management
import numpy as np
import torch
from comfy_api.input_impl import VideoFromFile
from PIL import Image

from . import client
from .client import DropRouterError

AUTO = "auto"
MAX_CHAT_IMAGES = 8


def capabilities(row: dict) -> dict:
    return row.get("capabilities") or {}


def media_rows(kind: str, *needs: tuple[str, ...]) -> list[dict]:
    """Image or video models whose required files are one of ``needs``."""
    wanted = {frozenset(n) for n in needs}
    return [
        row
        for row in client.models().values()
        if row.get("type") == kind
        and "vector" not in row["id"]  # Those return SVG, which an IMAGE can't hold.
        and frozenset(capabilities(row).get("required_media") or ()) in wanted
    ]


def menu(rows: list[dict], preferred: str, tooltip: str):
    names = sorted(row["id"] for row in rows) or [preferred]
    default = preferred if preferred in names else names[0]
    return (names, {"default": default, "tooltip": tooltip})


def prompt_input():
    return ("STRING", {"multiline": True, "default": ""})


def run_input():
    # Not called "seed": ComfyUI changes a seed after every run, and here each change is a new charge.
    return ("INT", {"default": 1, "min": 1, "max": 1_000_000,
                    "tooltip": "Change this to make a new result. The same number reuses the last one for free."})


def price_input(unit: str):
    return ("FLOAT", {"default": 0.0, "min": 0.0, "max": 100.0, "step": 0.001, "round": False,
                      "tooltip": f"The most to pay per {unit}, in US dollars. 0 means the price listed now."})


def to_png(image: torch.Tensor) -> bytes:
    pixels = (image[..., :3].cpu().numpy() * 255).round().clip(0, 255).astype(np.uint8)
    buffer = BytesIO()
    Image.fromarray(pixels).save(buffer, "PNG")
    return buffer.getvalue()


def to_tensor(data: bytes) -> torch.Tensor:
    try:
        picture = Image.open(BytesIO(data)).convert("RGB")
    except OSError as error:
        raise DropRouterError("The model made a file that ComfyUI can't open as an image.") from error
    pixels = np.asarray(picture).astype(np.float32) / 255
    return torch.from_numpy(pixels)[None]


def wait(seconds: float) -> None:
    """Sleep, but stop soon after Cancel is pressed."""
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        comfy.model_management.throw_exception_if_processing_interrupted()
        time.sleep(0.25)


def request(model: str, prompt: str, max_price_usd: float, files: dict | None = None) -> tuple[dict, dict]:
    """Check the inputs against the model, upload its files, and return the model and the request body."""
    if not prompt.strip():
        raise DropRouterError("Write a prompt.")
    row = client.find(model)
    needs = capabilities(row).get("required_media") or []
    files = {name: image for name, image in (files or {}).items() if image is not None}
    for name in needs:
        if name not in files:
            raise DropRouterError(f"{model} needs {name}.")
    for name in files:
        if name not in needs:
            raise DropRouterError(f"{model} does not use {name}. Disconnect it or pick another model.")
    # A backup supplier can cost more than the listed price, so there is always a limit.
    body = {"model": model, "prompt": prompt, "max_unit_usd": max_price_usd or row["pricing"]["usd"]}
    return row, {**body, **{name: client.upload(to_png(image[0])) for name, image in files.items()}}


def make_image(model, prompt, aspect_ratio, max_price_usd, files=None):
    if aspect_ratio != AUTO:
        ratios = capabilities(client.find(model)).get("aspect_ratios") or []
        shape = capabilities(client.find(model)).get("shape_mode")
        if shape != "selectable" or aspect_ratio not in ratios:
            options = ", ".join([AUTO, *(ratios if shape == "selectable" else [])])
            raise DropRouterError(f"{model} does not offer {aspect_ratio}. It offers: {options}")
    _, body = request(model, prompt, max_price_usd, files)
    if aspect_ratio != AUTO:
        body["aspect_ratio"] = aspect_ratio
    return (to_tensor(client.generate(body, wait)),)


def make_video(model, prompt, seconds, max_price_usd, files=None):
    durations = client.find(model).get("durations") or []
    if seconds and seconds not in durations:
        raise DropRouterError(f"{model} makes clips of {', '.join(map(str, durations))} seconds.")
    _, body = request(model, prompt, max_price_usd, files)
    body["seconds"] = seconds or min(durations)
    return (VideoFromFile(BytesIO(client.generate(body, wait))),)


class DropRouterNode:
    CATEGORY = "DropRouter"
    FUNCTION = "run"

    @classmethod
    def VALIDATE_INPUTS(cls, model):
        # Naming "model" here skips ComfyUI's menu check, so a retired model gets a clear message when it runs.
        return True


class DropRouterText(DropRouterNode):
    DESCRIPTION = "Ask a text model. Connect images to a model that can see them, for example to describe a picture."
    RETURN_TYPES = ("STRING",)
    RETURN_NAMES = ("text",)

    @classmethod
    def INPUT_TYPES(cls):
        rows = [r for r in client.models().values() if r.get("type") == "chat"]
        return {
            "required": {
                "model": menu(rows, "gemini-3-5-flash-lite", "Prices: droprouter.com/models"),
                "prompt": prompt_input(),
                "system": prompt_input(),
                "max_tokens": ("INT", {"default": 4096, "min": 1, "max": 128000,
                                       "tooltip": "The longest answer, including any thinking."}),
                "run": run_input(),
            },
            "optional": {"images": ("IMAGE",)},
        }

    def run(self, model, prompt, system, max_tokens, run, images=None):
        if not prompt.strip():
            raise DropRouterError("Write a prompt.")
        route = capabilities(client.find(model)).get("endpoints", {}).get("/v1/messages", {})
        pictures = [] if images is None else [to_png(image) for image in images]
        if pictures and "image" not in route.get("input_modalities", []):
            raise DropRouterError(f"{model} can't see images. Pick another model or disconnect them.")
        if len(pictures) > MAX_CHAT_IMAGES:
            raise DropRouterError(f"Connect up to {MAX_CHAT_IMAGES} images.")
        max_tokens = min(max_tokens, route.get("max_output_tokens") or max_tokens)
        return (client.chat(model, prompt, system, max_tokens, pictures),)


class DropRouterImage(DropRouterNode):
    DESCRIPTION = "Make an image from text."
    RETURN_TYPES = ("IMAGE",)
    NEEDS: tuple = ((),)
    PREFERRED = "z-image-turbo"

    @classmethod
    def INPUT_TYPES(cls):
        rows = media_rows("image", *cls.NEEDS)
        ratios = {ratio for row in rows for ratio in capabilities(row).get("aspect_ratios") or ()}
        ordered = sorted(ratios, key=lambda r: (r != "1:1", [int(n) for n in r.split(":")]))
        return {
            "required": {
                "model": menu(rows, cls.PREFERRED, "Prices: droprouter.com/models"),
                "prompt": prompt_input(),
                "aspect_ratio": ([AUTO, *ordered], {"tooltip": "auto leaves the shape to the model."}),
                "max_price_usd": price_input("image"),
                "run": run_input(),
            }
        }

    @classmethod
    def VALIDATE_INPUTS(cls, model, aspect_ratio):
        return True

    def run(self, model, prompt, aspect_ratio, max_price_usd, run):
        return make_image(model, prompt, aspect_ratio, max_price_usd)


class DropRouterEditImage(DropRouterImage):
    DESCRIPTION = "Change an image with a prompt. The image is uploaded to DropRouter for 20 minutes."
    NEEDS = (("image",),)
    PREFERRED = "muse-image-edit"

    @classmethod
    def INPUT_TYPES(cls):
        inputs = super().INPUT_TYPES()
        return {"required": {"image": ("IMAGE",), **inputs["required"]}}

    def run(self, image, model, prompt, aspect_ratio, max_price_usd, run):
        return make_image(model, prompt, aspect_ratio, max_price_usd, {"image": image})


class DropRouterVideo(DropRouterNode):
    DESCRIPTION = "Make a video from text."
    RETURN_TYPES = ("VIDEO",)
    NEEDS: tuple = ((),)
    PREFERRED = "seedance-1-5-pro-text-to-video"

    @classmethod
    def INPUT_TYPES(cls):
        return {
            "required": {
                "model": menu(media_rows("video", *cls.NEEDS), cls.PREFERRED, "Prices: droprouter.com/models"),
                "prompt": prompt_input(),
                "seconds": ("INT", {"default": 0, "min": 0, "max": 20,
                                    "tooltip": "0 is the shortest clip the model makes."}),
                "max_price_usd": price_input("second"),
                "run": run_input(),
            }
        }

    def run(self, model, prompt, seconds, max_price_usd, run):
        return make_video(model, prompt, seconds, max_price_usd)


class DropRouterImageToVideo(DropRouterVideo):
    DESCRIPTION = "Make a video from an image and a prompt. Images are uploaded to DropRouter for 20 minutes."
    NEEDS = (("image",), ("image", "end_image"))
    PREFERRED = "dr-wan-3-0-image-to-video"

    @classmethod
    def INPUT_TYPES(cls):
        inputs = super().INPUT_TYPES()
        return {
            "required": {"image": ("IMAGE",), **inputs["required"]},
            "optional": {"end_image": ("IMAGE", {"tooltip": "The last frame, for models that use one."})},
        }

    def run(self, image, model, prompt, seconds, max_price_usd, run, end_image=None):
        return make_video(model, prompt, seconds, max_price_usd, {"image": image, "end_image": end_image})


NODE_CLASS_MAPPINGS = {
    "DropRouterText": DropRouterText,
    "DropRouterImage": DropRouterImage,
    "DropRouterEditImage": DropRouterEditImage,
    "DropRouterVideo": DropRouterVideo,
    "DropRouterImageToVideo": DropRouterImageToVideo,
}

NODE_DISPLAY_NAME_MAPPINGS = {
    "DropRouterText": "DropRouter Text",
    "DropRouterImage": "DropRouter Image",
    "DropRouterEditImage": "DropRouter Edit Image",
    "DropRouterVideo": "DropRouter Video",
    "DropRouterImageToVideo": "DropRouter Image to Video",
}
