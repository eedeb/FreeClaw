"""generate_image: the agent makes images, with OpenAI's GPT Image (from Talon).

One tool, among the file tools. It calls OpenAI's images endpoint with the key
of your OpenAI provider (the one quick setup adds, or any provider on
api.openai.com), saves the PNG in the agent's files, and shows it to the model
itself (a ToolText image) so it can check what it made before showing you.

  * Model: "flare" (fast, the default) or "sunburst" (more detailed), GPT Image
    2.6's two; FC_IMAGE_MODEL_FLARE / FC_IMAGE_MODEL_SUNBURST name them.
  * Only in a turn someone's watching (a message, not a scheduled task): an
    image costs money, and nobody asked for one unattended. On Talon every image
    also waits for an approval card; self-hosted, on your own key, it doesn't.
  * About $0.03-0.06 an image at medium quality (OpenAI's prices).

FC_IMAGES=off switches it off.
"""
import base64
import functools
import os
import re
import time
from urllib.parse import urlparse

import httpx

from src.logging_setup import get_logger

logger = get_logger(__name__)

TOOL_NAME = "generate_image"
MODELS = {"flare": os.environ.get("FC_IMAGE_MODEL_FLARE", "gpt-image-2.6-flare"),
          "sunburst": os.environ.get("FC_IMAGE_MODEL_SUNBURST", "gpt-image-2.6-sunburst")}
QUALITIES = ("low", "medium", "high")
SIZES = ("1024x1024", "1024x1536", "1536x1024")
TIMEOUT = 240
OPENAI_HOST = "api.openai.com"

TOOL = {
    "type": "function",
    "function": {
        "name": TOOL_NAME,
        "description": (
            "Make a new image from a description (AI image generation, GPT Image 2.6). Only when "
            "they ask for a generated image or picture; for a post or graphic built from their "
            "own photos and text, design it as a page instead. Each image costs a few cents on "
            "their OpenAI account. Saved in their files."),
        "parameters": {
            "type": "object",
            "properties": {
                "prompt": {"type": "string", "description": "What to draw: subject, style, colours, text in it."},
                "model": {"type": "string", "enum": list(MODELS),
                          "description": "flare (fast, the default) or sunburst (more detailed, slower)."},
                "quality": {"type": "string", "enum": list(QUALITIES), "description": "Default medium."},
                "size": {"type": "string", "enum": list(SIZES), "description": "Default 1024x1024."},
                "transparent": {"type": "boolean", "description": "A transparent background (a logo, a sticker)."},
                "filename": {"type": "string", "description": "Optional name for the PNG."},
            },
            "required": ["prompt"],
        },
    },
}


def enabled():
    return os.environ.get("FC_IMAGES", "on").strip().lower() not in ("off", "0", "false", "no")


def options(args):
    """The call's settings, each one checked: (model, quality, size, transparent)."""
    args = args if isinstance(args, dict) else {}
    model = args.get("model") if args.get("model") in MODELS else "flare"
    quality = args.get("quality") if args.get("quality") in QUALITIES else "medium"
    size = args.get("size") if args.get("size") in SIZES else "1024x1024"
    return model, quality, size, bool(args.get("transparent"))


def openai_key(providers):
    """The key of the first enabled provider on OpenAI's own endpoint, or None."""
    for p in providers or []:
        try:
            host = urlparse(str(p.get("url") or "")).hostname
        except ValueError:
            continue
        if host == OPENAI_HOST and p.get("key") and p.get("enabled", True):
            return p["key"]
    return None


def safe_name(name, prompt):
    base = re.sub(r"[^A-Za-z0-9_-]+", "-", os.path.splitext(str(name or ""))[0]).strip("-")[:60]
    if not base:
        base = re.sub(r"[^a-z0-9]+", "-", str(prompt or "").lower()).strip("-")[:40] or "image"
    return f"{base}-{time.strftime('%Y%m%d-%H%M%S')}.png"


def _post(key, body):
    r = httpx.post("https://api.openai.com/v1/images/generations", json=body, timeout=TIMEOUT,
                   headers={"Authorization": f"Bearer {key}"})
    try:
        return r.status_code, r.json()
    except ValueError:
        return r.status_code, {}


def run(args, key, static_dir, static_url, tool_text, interactive=True, post=None):
    """Make the image. Returns the tool's answer (a ToolText with the image
    when it worked)."""
    if not enabled():
        return "Image generation is switched off on this FreeClaw (FC_IMAGES)."
    if not interactive:
        return ("This was NOT done: an image is only made when someone asked for it in the chat, "
                "not in a scheduled task. Say what you'd make instead.")
    if not key:
        return ("This was NOT done: making images needs an OpenAI provider (Settings → Providers → "
                "Quick setup). Tell them; don't try another way.")
    args = args if isinstance(args, dict) else {}
    prompt = str(args.get("prompt") or "").strip()
    if not prompt:
        return "Say what the image should show (prompt)."
    if len(prompt) > 4000:
        return "That prompt is too long (4,000 characters at most)."
    model, quality, size, transparent = options(args)
    body = {"model": MODELS[model], "prompt": prompt, "quality": quality, "size": size, "n": 1,
            "background": "transparent" if transparent else "auto"}
    try:
        status, data = (post or _post)(key, body)
    except Exception as e:                       # noqa: BLE001 — said as the tool's answer
        return f"The image couldn't be made: {type(e).__name__}."
    if status != 200 or not isinstance(data, dict) or not (data.get("data") or [{}])[0].get("b64_json"):
        message = ((data or {}).get("error") or {}).get("message") if isinstance(data, dict) else ""
        return f"The image couldn't be made ({status}{': ' + message if message else ''})."
    png = base64.b64decode(data["data"][0]["b64_json"])
    name = safe_name(args.get("filename"), prompt)
    os.makedirs(static_dir, exist_ok=True)
    with open(os.path.join(static_dir, name), "wb") as f:
        f.write(png)
    link = static_url(static_dir, name)
    text = (f"Made {name} ({size}, {model}, {quality}), saved in their files. It's attached below: "
            f"check it matches what they asked for. Then show it to them in your reply as a "
            f"markdown image, exactly: ![{name}]({link})")
    return tool_text(text, [f"data:image/png;base64,{base64.b64encode(png).decode('ascii')}"])


def install(agent, log=None):
    """generate_image among the file tools. Idempotent."""
    if getattr(agent, "_fc_image_gen", False):
        return []
    build, run_tool = getattr(agent, "build_file_tools", None), getattr(agent, "_run_tool", None)
    if build is None or run_tool is None:
        return ["agent.build_file_tools / _run_tool"]
    agent._fc_image_gen = True

    @functools.wraps(build)
    def build_file_tools(*a, **kw):
        tools = build(*a, **kw)
        if not enabled() or any(agent._tool_name(t) == TOOL_NAME for t in tools):
            return tools
        return list(tools) + [TOOL]

    @functools.wraps(run_tool)
    def _run_tool(command_name, args_dict, *a, **kw):
        if command_name != TOOL_NAME:
            return run_tool(command_name, args_dict, *a, **kw)
        try:
            import src.approvals as approvals
            import src.mcp_client as mcp_client
            sess = agent._sess()
            return run(args_dict, openai_key(agent.read_providers()), sess.static_dir, agent._static_url,
                       mcp_client.ToolText, interactive=approvals.is_interactive())
        except Exception as e:                   # noqa: BLE001
            logger.exception("generate_image failed")
            return f"The image couldn't be made ({type(e).__name__})."

    agent.build_file_tools = build_file_tools
    agent._run_tool = _run_tool
    return []
