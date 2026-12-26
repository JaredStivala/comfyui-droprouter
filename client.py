"""Calls to DropRouter. The key goes only to droprouter.com, and a paid request is never repeated."""

from __future__ import annotations

import base64
import json
import logging
import os
import time
from pathlib import Path
from urllib.parse import urljoin, urlsplit

import requests

ORIGIN = "https://droprouter.com"
HEADERS = {"User-Agent": "comfyui-droprouter"}
SETTING = "DropRouter.ApiKey"
LIST_SECONDS = 600
RETRY_LIST_SECONDS = 30
POLL_SECONDS = 5
JOB_SECONDS = 30 * 60

log = logging.getLogger("comfyui-droprouter")
_list: dict = {"models": {}, "next": 0.0}


class DropRouterError(RuntimeError):
    pass


def api_key() -> str:
    key = os.environ.get("DROPROUTER_API_KEY", "").strip()
    if not key:
        try:
            import folder_paths

            path = Path(folder_paths.get_user_directory()) / "default" / "comfy.settings.json"
            key = str(json.loads(path.read_text("utf-8")).get(SETTING) or "").strip()
        except (ImportError, OSError, ValueError):
            key = ""
    if not key:
        raise DropRouterError(
            "Add a DropRouter API key in Settings > DropRouter, or set DROPROUTER_API_KEY and restart ComfyUI. "
            "Create one at https://droprouter.com/#api-keys"
        )
    return key


def models() -> dict[str, dict]:
    """The public model list by ID. Keeps the last good list if a refresh fails."""
    now = time.monotonic()
    if now >= _list["next"]:
        try:
            # The list is public, so no key is sent.
            response = requests.get(f"{ORIGIN}/v1/models", headers=HEADERS, timeout=8)
            response.raise_for_status()
            _list["models"] = {row["id"]: row for row in response.json()["data"]}
            _list["next"] = now + LIST_SECONDS
        except (requests.RequestException, ValueError, KeyError) as error:
            log.warning("Could not read DropRouter's model list: %s", error)
            _list["next"] = now + RETRY_LIST_SECONDS
    return _list["models"]


def find(model: str) -> dict:
    row = models().get(model)
    if row is None:
        reason = "is not on DropRouter now. Pick another model" if models() else "could not be checked. Try again"
        raise DropRouterError(f"{model} {reason}. See https://droprouter.com/models")
    return row


def _message(response: requests.Response) -> str:
    try:
        text = response.json()["error"]["message"]
    except (ValueError, KeyError, TypeError):
        text = "No details."
    hint = {
        401: " Create one at https://droprouter.com/#api-keys",
        402: " Check your balance at https://droprouter.com/#billing",
        409: " Run again to use the current price.",
    }.get(response.status_code, "")
    return f"DropRouter {response.status_code}: {text}{hint}"


def _send(method: str, path: str, *, timeout: int, **kwargs) -> dict:
    headers = {**HEADERS, "Authorization": f"Bearer {api_key()}", **kwargs.pop("headers", {})}
    try:
        # A redirect could take the key to another address, so none is followed.
        response = requests.request(
            method, ORIGIN + path, headers=headers, timeout=(10, timeout), allow_redirects=False, **kwargs
        )
    except requests.ConnectTimeout as error:
        raise DropRouterError("Could not reach DropRouter. Nothing was sent.") from error
    except requests.RequestException as error:
        raise DropRouterError(
            "Lost the connection to DropRouter. Check Usage at https://droprouter.com before you run it again."
        ) from error
    if response.status_code == 409:
        _list["next"] = 0.0
    if response.status_code not in (200, 202):
        error = DropRouterError(_message(response))
        error.status = response.status_code
        raise error
    return response.json()


def chat(model: str, prompt: str, system: str, max_tokens: int, images: list[bytes]) -> str:
    content = [
        {"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": base64.b64encode(i).decode()}}
        for i in images
    ]
    body = {
        "model": model,
        "max_tokens": max_tokens,
        "messages": [{"role": "user", "content": [*content, {"type": "text", "text": prompt}]}],
    }
    if system.strip():
        body["system"] = system
    answer = _send("POST", "/v1/messages", timeout=600, json=body)
    text = "".join(block.get("text", "") for block in answer.get("content", []) if block.get("type") == "text")
    if not text.strip():
        raise DropRouterError(f"{model} returned no text. A model that thinks first may need a higher max_tokens.")
    return text


def upload(png: bytes) -> str:
    """Store a picture for 20 minutes at a random address, because the models fetch their input from one."""
    return _send("POST", "/v1/inputs", timeout=120, data=png, headers={"Content-Type": "image/png"})["url"]


def generate(body: dict, wait=time.sleep) -> bytes:
    """Make one image or video and return the file. ``wait`` may raise to stop waiting."""
    result = _send("POST", "/v1/generate", timeout=300, json=body)
    if result.get("poll_url"):
        result = _finish(result["poll_url"], wait)
    if result.get("total_usd") is not None:
        log.info("%s cost $%s", body["model"], result["total_usd"])
    first = (result.get("data") or [{}])[0]
    if first.get("b64_json"):
        return base64.b64decode(first["b64_json"])
    url = result.get("url") or first.get("url")
    if not url:
        raise DropRouterError(f"{body['model']} returned no file. Check Usage at https://droprouter.com")
    return _download(urljoin(ORIGIN, url))


def _finish(poll_url: str, wait) -> dict:
    if not poll_url.startswith("/v1/jobs/"):
        raise DropRouterError("DropRouter returned an unexpected job address.")
    log.info("Waiting for %s", poll_url)
    deadline, misses = time.monotonic() + JOB_SECONDS, 0
    while time.monotonic() < deadline:
        wait(POLL_SECONDS)
        try:
            result = _send("GET", poll_url, timeout=60)
            misses = 0
        except DropRouterError as error:
            # One failed check is not a failed job. The job itself is not sent again.
            misses += 1
            if getattr(error, "status", 500) < 500 or misses > 5:
                raise
            continue
        if result.get("status") == "succeeded":
            return result
        if result.get("status") not in ("queued", "pending"):
            raise DropRouterError("The model did not make a file. No credit was used.")
    raise DropRouterError(f"Still not ready after {JOB_SECONDS // 60} minutes. Check Usage at https://droprouter.com")


def _download(url: str) -> bytes:
    ours = urlsplit(url)[:2] == urlsplit(ORIGIN)[:2]
    if not url.startswith("https://") and not ours:
        raise DropRouterError("DropRouter returned an unexpected file address.")
    headers = {**HEADERS, **({"Authorization": f"Bearer {api_key()}"} if ours else {})}
    # Downloading is free, so it may be tried again.
    for attempt in range(3):
        try:
            response = requests.get(url, headers=headers, timeout=(10, 300), allow_redirects=not ours)
            if response.status_code == 200:
                return response.content
            problem = f"HTTP {response.status_code}"
        except requests.RequestException as error:
            problem = type(error).__name__
        time.sleep(attempt)
    raise DropRouterError(f"The file was made but could not be downloaded ({problem}).")
