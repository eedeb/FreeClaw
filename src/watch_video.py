"""The agent watches videos: watch_video. From Talon (FreeClaw's hosted version).

One tool, for a link to a video on almost any site (YouTube, TikTok, Reddit,
Instagram, X, Vimeo, a plain .mp4 ...) or a video file in the agent's files
(one the person sent in the chat). It hands back, in one answer:

* what the video is: title, channel, site, length, date, description;
* what's said in it: the site's own captions when it has them (free), or
  else the audio turned into text on your OpenAI key (FC_TRANSCRIBE_MODEL,
  gpt-4o-mini-transcribe: about $0.003 a minute);
* what it looks like: the thumbnail and a few frames from across the video,
  attached as images the model sees (src/mcp_client.py ToolText);
* how it's made and how it moves, which a few stills can't show: the
  picture's size, frame rate and codec, the sound's, and how much of the
  picture changes from one frame to the next, with any hard cuts.

Getting it: yt-dlp, with its ordinary settings: no cookies, no logins, nothing
that gets around a site's checks. A site that refuses (YouTube's "sign in to
confirm you're not a bot") gets the link-preview details instead (oEmbed, or
the page's og: tags), and the agent is told to ask for the file. A file sent
in the chat always works.

Safety: a media file from anywhere is exactly what decoder exploits come in,
so ffprobe and ffmpeg never run loose. With bubblewrap installed (`bwrap`, on
most Linux), they run in its walls: the system's programs read-only, the
video's scratch folder, no network, nothing else of the machine; otherwise
under memory, CPU, file-size and time limits. yt-dlp never runs ffmpeg itself.

Needs ffmpeg and yt-dlp (requirements.txt). FC_VIDEOS=off switches it off;
FC_VIDEO_SANDBOX=off skips bubblewrap.
"""
import base64
import html
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

TOOL_NAME = "watch_video"
ENABLED = os.environ.get("FC_VIDEOS", "on").strip().lower() not in ("off", "0", "false", "no")
MAX_FRAMES = 8
DEFAULT_FRAMES = 4
FRAME_WIDTH = 640
# Transcribed at most per call (longer videos: the first this many minutes).
MAX_TRANSCRIBE_SECONDS = int(os.environ.get("FC_VIDEO_MAX_MINUTES", "60")) * 60
PIECE_SECONDS = 900                     # one transcription request each
MAX_DOWNLOAD_BYTES = int(os.environ.get("FC_VIDEO_MAX_MB", "300")) * 2**20
MAX_VIDEO_SECONDS = 4 * 3600            # longer than this isn't downloaded
TRANSCRIPT_IN_ANSWER = 14000            # characters; the rest goes to a file
DOWNLOAD_TIMEOUT = 240
TRANSCRIBE_MODEL = os.environ.get("FC_TRANSCRIBE_MODEL", "gpt-4o-mini-transcribe")
# Two videos at a time on the whole server: it's a small machine.
_busy = threading.BoundedSemaphore(2)

TOOL = {
    "type": "function",
    "function": {
        "name": TOOL_NAME,
        "description": (
            "Watch a video: a link (YouTube, TikTok, Instagram reel, Reddit, X, Vimeo, any page "
            "with a video) or a video file in their files (one they sent). Returns its title, "
            "channel, length and description, a transcript of what's said, and the thumbnail and "
            "frames from across it as images you can see. Transcribing speech costs a little on "
            "the OpenAI key (free when the site has captions)."),
        "parameters": {
            "type": "object",
            "properties": {
                "source": {"type": "string",
                           "description": "The video's link, or its path in their files (e.g. uploads/clip.mp4)."},
                "frames": {"type": "integer", "minimum": 0, "maximum": MAX_FRAMES,
                           "description": f"Frames to look at, spread across the video (default {DEFAULT_FRAMES}; "
                                          "0 for none)."},
                "transcript": {"type": "boolean",
                               "description": "Get what's said (default true). False skips it and its cost."},
            },
            "required": ["source"],
        },
    },
}

VIDEO_EXTS = (".mp4", ".mov", ".m4v", ".webm", ".mkv", ".avi", ".3gp", ".mpeg", ".mpg", ".ogv",
              ".mp3", ".m4a", ".wav", ".ogg", ".opus", ".aac", ".flac")


# ── the sandbox, for anything that decodes the video ─────────────────────

def _tool(name):
    return shutil.which(name) or f"/usr/bin/{name}"


def _limits(memory_mb, seconds):
    def apply():
        import resource
        # Address space, not memory: ffmpeg's threads reserve far more than
        # they use, so this is a runaway guard, not a tight cap.
        cap = max(memory_mb * 6, 4096) * 2**20
        resource.setrlimit(resource.RLIMIT_AS, (cap, cap))
        resource.setrlimit(resource.RLIMIT_CPU, (seconds, seconds + 5))
        resource.setrlimit(resource.RLIMIT_FSIZE, (MAX_DOWNLOAD_BYTES, MAX_DOWNLOAD_BYTES))
        os.setsid()
    return apply


def walls(workdir):
    """bubblewrap's walls for a decoder: the system's programs read-only, the
    scratch folder at /work, no network, nothing else of the machine. [] when
    there's no bwrap (or FC_VIDEO_SANDBOX=off): limits only, then."""
    if os.environ.get("FC_VIDEO_SANDBOX", "on").strip().lower() in ("off", "0", "false", "no"):
        return []
    bwrap = shutil.which("bwrap")
    if not bwrap:
        return []
    out = [bwrap, "--unshare-all", "--die-with-parent", "--new-session", "--proc", "/proc", "--dev", "/dev",
           "--tmpfs", "/tmp", "--bind", workdir, "/work", "--chdir", "/work"]
    for path in ("/usr", "/lib", "/lib64", "/lib32", "/bin", "/sbin", "/etc/alternatives", "/etc/ld.so.cache",
                 "/etc/fonts", "/opt/homebrew", "/nix"):
        if os.path.exists(path):
            out += ["--ro-bind", path, path]
    return out


def _sandbox_run(workdir, argv, seconds=180, memory_mb=768):
    """Run ffmpeg/ffprobe on what's in `workdir` (at /work inside the walls),
    with memory, CPU and time limits. Returns (rc, stdout, stderr)."""
    if argv[0] not in ("/usr/bin/ffmpeg", "/usr/bin/ffprobe"):
        raise ValueError("only ffmpeg and ffprobe")
    prog = _tool(os.path.basename(argv[0]))
    wall = walls(workdir)
    if wall:
        command = wall + [prog, *argv[1:]]
        cwd = "/"
    else:
        # No walls: the same names, from the scratch folder.
        command = [prog] + [a.replace("/work/", "") if a.startswith("/work/") else a for a in argv[1:]]
        cwd = workdir
    try:
        r = subprocess.run(command, env={"PATH": "/usr/bin:/bin", "HOME": "/work" if wall else workdir,
                                         "LANG": "C.UTF-8"},
                           cwd=cwd, capture_output=True, timeout=seconds + 20, stdin=subprocess.DEVNULL,
                           preexec_fn=None if wall else _limits(memory_mb, seconds))
    except subprocess.TimeoutExpired:
        return 124, "", "took too long"
    return r.returncode, r.stdout.decode("utf-8", "replace"), r.stderr.decode("utf-8", "replace")


def probe(workdir, name):
    """(duration seconds or None, has video, has audio) of /work/<name>."""
    return probe_details(workdir, name)[:3]


def _rate(text):
    """A frame rate ffprobe gives as "30/1" or "30000/1001", as a number."""
    try:
        num, _, den = str(text or "").partition("/")
        value = float(num) / float(den or 1)
    except (TypeError, ValueError, ZeroDivisionError):
        return None
    return value if 0 < value < 1000 else None


def stream_lines(streams):
    """"Picture: …" and "Sound: …" lines for the answer, from ffprobe's
    streams."""
    lines = []
    video = next((s for s in streams if s.get("codec_type") == "video"
                  and (s.get("disposition") or {}).get("attached_pic") != 1), None)
    if video:
        bits = []
        if video.get("width") and video.get("height"):
            bits.append(f"{video['width']}x{video['height']}")
        fps = _rate(video.get("avg_frame_rate")) or _rate(video.get("r_frame_rate"))
        if fps:
            bits.append(f"{fps:.3g} fps")
        if video.get("codec_name"):
            bits.append(str(video["codec_name"]))
        if bits:
            lines.append("Picture: " + ", ".join(bits))
    audio = next((s for s in streams if s.get("codec_type") == "audio"), None)
    if audio:
        bits = [str(audio["codec_name"])] if audio.get("codec_name") else []
        try:
            bits.append(f"{int(audio.get('sample_rate')) / 1000:g} kHz")
        except (TypeError, ValueError):
            pass
        channels = audio.get("channels")
        if channels:
            bits.append({1: "mono", 2: "stereo"}.get(channels, f"{channels} channels"))
        if bits:
            lines.append("Sound: " + ", ".join(bits))
    return lines


def probe_details(workdir, name):
    """(duration or None, has video, has audio, ["Picture: …", "Sound: …"])
    of /work/<name>, from one ffprobe."""
    rc, out, _ = _sandbox_run(workdir, ["/usr/bin/ffprobe", "-v", "error", "-print_format", "json",
                                        "-show_format", "-show_streams", name], seconds=60, memory_mb=256)
    try:
        info = json.loads(out) if rc == 0 else {}
    except ValueError:
        info = {}
    streams = info.get("streams") or []
    try:
        duration = float((info.get("format") or {}).get("duration") or 0) or None
    except (TypeError, ValueError):
        duration = None
    video = any(s.get("codec_type") == "video" and (s.get("disposition") or {}).get("attached_pic") != 1
                for s in streams)
    audio = any(s.get("codec_type") == "audio" for s in streams)
    return duration, video, audio, stream_lines(streams)


# ── how it moves ─────────────────────────────────────────────
#
# Each frame (sampled MOTION_FPS a second, shrunk, grey) is compared with the
# one before, pixel by pixel: a pixel that changed by more than MOTION_PIXEL
# (0-255) has changed, and a frame where more than MOTION_STILL percent of the
# picture changed has moved. Two things come of it that four frames can't
# show: the share of frames that move, per stretch of the video (an animation
# that keeps moving is near 100%, still pictures with things popping in a few
# percent), and how much of the picture changes when it moves (a small part
# wiggling over a still background is around 1%, a moving scene far more).
# Hard cuts are ffmpeg's scene-change detector. Only the first MOTION_SECONDS
# are looked at, to keep it quick.
MOTION_FPS = 10
MOTION_PIXEL = 10
MOTION_STILL = 0.05
MOTION_CUT = 10.0
MOTION_SECONDS = 180
MOTION_BUCKETS = 30


def motion(workdir, name, duration=None):
    """{"moving": % of frames that change, "buckets": [%...], "step": seconds
    per bucket, "area": average % of the picture that changes in a frame that
    moves, "area_max": the most in any frame, "cuts": [seconds...],
    "seconds": how much was looked at}, or None when it couldn't be
    measured."""
    argv = ["/usr/bin/ffmpeg", "-v", "error", "-nostats", "-threads", "1", "-t", str(MOTION_SECONDS),
            "-i", name, "-map", "0:v:0", "-an", "-threads", "1", "-vf",
            f"fps={MOTION_FPS},scale=160:-2,scdet=threshold={MOTION_CUT:g},format=gray,"
            f"tblend=all_mode=difference,lutyuv=y='if(gt(val\\,{MOTION_PIXEL})\\,255\\,0)',"
            "signalstats,metadata=print:file=motion.txt",
            "-f", "null", "-"]
    try:
        rc, _, _ = _sandbox_run(workdir, argv, seconds=120, memory_mb=512)
        with open(os.path.join(workdir, "motion.txt"), encoding="utf-8", errors="replace") as f:
            text = f.read()
    except (OSError, subprocess.SubprocessError):
        return None
    return motion_from(text, duration)


def motion_from(text, duration=None):
    """motion()'s answer from ffmpeg's metadata=print output."""
    frames_at, cuts, t = [], [], None
    for line in text.splitlines():
        m = re.search(r"pts_time:([\d.]+)", line)
        if m:
            t = float(m.group(1))
            continue
        if t is None:
            continue
        m = re.match(r"lavfi\.signalstats\.YAVG=([\d.]+)", line.strip())
        if m:
            # The changed pixels are white (255) and the rest black, so the
            # mean brightness is the share of the picture that changed.
            area = float(m.group(1)) / 2.55
            frames_at.append((t, area > MOTION_STILL, area))
        elif re.match(r"lavfi\.scd\.time=", line.strip()):
            cuts.append(t)
    if len(frames_at) < 2:
        return None
    # tblend's first output is frame 2 minus frame 1: there is no "before"
    # for the very first frame, so it isn't counted.
    seconds = max(frames_at[-1][0] + 1.0 / MOTION_FPS, 1.0)
    step = max(1, -(-int(round(seconds)) // MOTION_BUCKETS))
    buckets = {}
    for at, moved, _area in frames_at:
        buckets.setdefault(int(at // step), []).append(moved)
    count = max(buckets) + 1
    shares = [round(100 * sum(buckets.get(i, [])) / len(buckets[i])) if buckets.get(i) else 0
              for i in range(count)]
    moving = round(100 * sum(m for _, m, _ in frames_at) / len(frames_at))
    areas = [a for _, m, a in frames_at if m]
    return {"moving": moving, "buckets": shares, "step": step, "cuts": cuts,
            "area": sum(areas) / len(areas) if areas else 0.0, "area_max": max(areas) if areas else 0.0,
            "seconds": seconds, "partial": bool(duration and duration > seconds + 1)}


def _pct(value):
    return f"{value:.1f}%" if value < 10 else f"{value:.0f}%"


def motion_line(m):
    """The answer's "Motion: …" line."""
    if not m:
        return None
    per = "second" if m["step"] == 1 else f"{m['step']} seconds"
    line = (f"Motion: {m['moving']}% of frames change from the one before (a picture that keeps "
            f"moving is near 100%, still pictures near 0%). By {per}: "
            + " ".join(str(v) for v in m["buckets"]) + ".")
    if m.get("area_max"):
        line += (f" Where it changes, {_pct(m['area'])} of the picture changes in a frame on average "
                 f"(at most {_pct(m['area_max'])}).")
    cuts = m["cuts"]
    if cuts:
        shown = ", ".join(_clock(c) for c in cuts[:8]) + (f" and {len(cuts) - 8} more" if len(cuts) > 8 else "")
        line += f" Hard cuts: {len(cuts)} ({shown})."
    else:
        line += " Hard cuts: none."
    if m["partial"]:
        line += f" (From the first {_clock(m['seconds'])}.)"
    return line


def frames(workdir, name, duration, count):
    """Up to `count` JPEGs from across the video: [(seconds, bytes)]."""
    if count <= 0:
        return []
    if duration and duration > 0:
        times = [duration * (i + 0.5) / count for i in range(count)]
    else:
        times = [0.0]
    argv = ["/usr/bin/ffmpeg", "-v", "error", "-y"]
    # One thread each: the sandbox caps its tasks, and the machine is small.
    for t in times:
        argv += ["-threads", "1", "-ss", f"{t:.2f}", "-i", name]
    for i, _t in enumerate(times):
        argv += ["-map", f"{i}:v:0", "-frames:v", "1", "-vf", f"scale='min({FRAME_WIDTH},iw)':-2",
                 "-threads", "1", "-q:v", "5", f"frame{i:02d}.jpg"]
    _sandbox_run(workdir, argv, seconds=120)
    out = []
    for i, t in enumerate(times):
        path = os.path.join(workdir, f"frame{i:02d}.jpg")
        if os.path.isfile(path) and os.path.getsize(path) > 0:
            with open(path, "rb") as f:
                out.append((t, f.read()))
    return out


def picture(workdir, name):
    """An image file (a thumbnail, any format) as a JPEG, re-encoded in the
    sandbox, or None."""
    _sandbox_run(workdir, ["/usr/bin/ffmpeg", "-v", "error", "-y", "-threads", "1", "-i", name, "-frames:v", "1",
                           "-vf", f"scale='min({FRAME_WIDTH},iw)':-2", "-threads", "1", "-q:v", "4",
                           "thumb.jpg"],
                 seconds=30, memory_mb=256)
    path = os.path.join(workdir, "thumb.jpg")
    if os.path.isfile(path) and os.path.getsize(path) > 0:
        with open(path, "rb") as f:
            return f.read()
    return None


def audio_pieces(workdir, name, seconds_cap):
    """Speech, as mono 16 kHz Opus in PIECE_SECONDS pieces: [(start, path)]."""
    _sandbox_run(workdir, ["/usr/bin/ffmpeg", "-v", "error", "-y", "-threads", "1", "-i", name,
                           "-t", str(int(seconds_cap)), "-vn", "-threads", "1", "-ac", "1", "-ar", "16000", "-c:a", "libopus", "-b:a", "24k",
                           "-f", "segment", "-segment_time", str(PIECE_SECONDS), "audio%03d.ogg"],
                 seconds=300, memory_mb=512)
    pieces = sorted(n for n in os.listdir(workdir) if re.fullmatch(r"audio\d{3}\.ogg", n))
    return [(i * PIECE_SECONDS, os.path.join(workdir, n)) for i, n in enumerate(pieces)]


# ── captions ──────────────────────────────────────────────────────────────

def _clock(seconds):
    seconds = int(seconds or 0)
    h, rest = divmod(seconds, 3600)
    m, s = divmod(rest, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m}:{s:02d}"


def vtt_text(vtt, every=30):
    """A WebVTT file as plain lines with a [m:ss] mark about every `every`
    seconds. Auto-captions repeat each line as it scrolls; repeats go."""
    out, last_line, mark = [], None, -every
    cue_start = 0.0
    for raw in vtt.splitlines():
        line = raw.strip()
        m = re.match(r"(\d+:)?(\d{1,2}):(\d{2})[.,]\d{3}\s+-->", line)
        if m:
            h = int((m.group(1) or "0:")[:-1])
            cue_start = h * 3600 + int(m.group(2)) * 60 + int(m.group(3))
            continue
        if not line or line == "WEBVTT" or line.startswith(("NOTE", "Kind:", "Language:", "STYLE")) \
                or re.fullmatch(r"\d+", line):
            continue
        text = html.unescape(re.sub(r"<[^>]+>", "", line)).strip()
        if not text or text == last_line:
            continue
        if cue_start - mark >= every:
            out.append(f"[{_clock(cue_start)}]")
            mark = cue_start
        out.append(text)
        last_line = text
    # Join into paragraphs between marks.
    paras, cur = [], []
    for piece in out:
        if piece.startswith("[") and piece.endswith("]"):
            if cur:
                paras.append(" ".join(cur))
            cur = [piece]
        else:
            cur.append(piece)
    if cur:
        paras.append(" ".join(cur))
    return "\n".join(paras)


def _pick_subs(folder):
    """The best caption file yt-dlp wrote: English made by people, then any
    made by people, then English automatic ones."""
    files = [n for n in os.listdir(folder) if n.endswith(".vtt")]
    if not files:
        return None

    def rank(n):
        lang = n.rsplit(".", 2)[-2].lower() if n.count(".") >= 2 else ""
        auto = "-orig" in lang or ".auto." in n
        return (0 if lang.startswith("en") else 1, 1 if auto else 0, n)
    return os.path.join(folder, sorted(files, key=rank)[0])


# ── online ────────────────────────────────────────────────────────────────

def _ytdlp(args, workdir, timeout=DOWNLOAD_TIMEOUT):
    """yt-dlp in `workdir`, with ordinary settings only (no cookies, no
    logins). It never runs ffmpeg itself: decoding is _sandbox_run's."""
    base = [sys.executable, "-m", "yt_dlp", "--ignore-config", "--no-playlist", "--no-warnings",
            "--socket-timeout", "20", "--retries", "2", "--no-progress", "--restrict-filenames",
            "--ffmpeg-location", "/nonexistent", "--no-post-overwrites", "--no-mtime",
            "--max-filesize", str(MAX_DOWNLOAD_BYTES), "--paths", workdir]
    if shutil.which("node"):
        base += ["--js-runtimes", "node"]
    env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "HOME": workdir, "LANG": "C.UTF-8"}
    try:
        r = subprocess.run(base + args, capture_output=True, timeout=timeout, cwd=workdir, env=env,
                           stdin=subprocess.DEVNULL)
    except subprocess.TimeoutExpired:
        return 124, "", "It took too long to fetch."
    return r.returncode, r.stdout.decode("utf-8", "replace"), r.stderr.decode("utf-8", "replace")


def _why(stderr):
    """yt-dlp's error, said plainly."""
    text = " ".join(l for l in stderr.splitlines() if "ERROR" in l) or stderr.strip()
    low = text.lower()
    if "not a bot" in low or "sign in" in low or "login" in low or "authentication" in low \
            or "cookies" in low or "logged-in" in low:
        return "the site only shows this video to signed-in visitors, not to this server"
    if "unsupported url" in low:
        return "there's no video on that page that can be fetched"
    if "private" in low:
        return "the video is private"
    if "removed" in low or "unavailable" in low or "not available" in low:
        return "the video isn't available"
    if "max-filesize" in low or "larger than max" in low:
        return "the video is too big to fetch"
    text = re.sub(r"\s+", " ", re.sub(r"ERROR:\s*", "", text)).strip()
    return text[:200] or "it couldn't be fetched"


OEMBED = [
    (r"(^|\.)(youtube\.com|youtu\.be)$", "https://www.youtube.com/oembed?format=json&url="),
    (r"(^|\.)vimeo\.com$", "https://vimeo.com/api/oembed.json?url="),
    (r"(^|\.)tiktok\.com$", "https://www.tiktok.com/oembed?url="),
    (r"(^|\.)reddit\.com$", "https://www.reddit.com/oembed?url="),
    (r"(^|\.)(twitter\.com|x\.com)$", "https://publish.twitter.com/oembed?omit_script=1&url="),
    (r"(^|\.)dailymotion\.com$", "https://www.dailymotion.com/services/oembed?url="),
]
UA = "Mozilla/5.0 (compatible; FreeClaw/1.0)"


def _get(url, limit=5 * 2**20, timeout=15):
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept-Language": "en"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        if r.geturl().split(":", 1)[0] not in ("http", "https"):
            raise OSError("not http")
        return r.read(limit + 1)[:limit], r.headers.get_content_type()


def preview(url):
    """What a site publishes for link previews: {title, author, site,
    description, thumbnail}, from oEmbed or the page's og: tags."""
    host = (urllib.parse.urlsplit(url).hostname or "").lower()
    out = {}
    for pattern, endpoint in OEMBED:
        if re.search(pattern, host):
            try:
                body, _ = _get(endpoint + urllib.parse.quote(url, safe=""), limit=2**20)
                data = json.loads(body)
                out = {"title": data.get("title"), "author": data.get("author_name"),
                       "site": data.get("provider_name"), "thumbnail": data.get("thumbnail_url")}
            except (OSError, ValueError, urllib.error.URLError):
                out = {}
            break
    if not out.get("title") or not out.get("thumbnail"):
        try:
            body, kind = _get(url, limit=2 * 2**20)
            if kind == "text/html":
                page = body.decode("utf-8", "replace")

                def meta(prop):
                    m = re.search(r'<meta[^>]+(?:property|name)=["\']' + re.escape(prop)
                                  + r'["\'][^>]*content=["\']([^"\']*)', page, re.I) or \
                        re.search(r'<meta[^>]+content=["\']([^"\']*)["\'][^>]*(?:property|name)=["\']'
                                  + re.escape(prop) + r'["\']', page, re.I)
                    return html.unescape(m.group(1)).strip() if m else None
                out.setdefault("title", meta("og:title") or meta("twitter:title"))
                out["title"] = out.get("title") or meta("og:title") or meta("twitter:title")
                out["thumbnail"] = out.get("thumbnail") or meta("og:image") or meta("twitter:image")
                out["site"] = out.get("site") or meta("og:site_name")
                out["description"] = meta("og:description") or meta("description")
        except (OSError, ValueError, urllib.error.URLError):
            pass
    return {k: v for k, v in out.items() if v}


def _download_thumb(url, workdir):
    try:
        body, _ = _get(url, limit=8 * 2**20)
    except (OSError, ValueError, urllib.error.URLError):
        return None
    with open(os.path.join(workdir, "thumb.src"), "wb") as f:
        f.write(body)
    return picture(workdir, "thumb.src")


# ── the answer ────────────────────────────────────────────────────────────

def _resolve_file(files_dir, rel):
    """A file in the agent's files, by its path there; never outside them."""
    root = os.path.realpath(files_dir)
    rel = str(rel or "").strip().lstrip("/")
    for prefix in ("files/", "static/"):
        if rel.startswith(prefix) and not os.path.exists(os.path.join(root, rel)):
            rel = rel[len(prefix):]
    path = os.path.realpath(os.path.join(root, rel))
    if not path.startswith(root + os.sep) or not os.path.isfile(path):
        raise ValueError(f"There's no file {rel!r} in their files.")
    return path


def _transcribe(pieces, post, url, key, total_seconds):
    """[(start, text)], error."""
    texts = []
    for start, path in pieces:
        with open(path, "rb") as f:
            status, data = post(f"{url}/audio/transcriptions", key, f.read(), os.path.basename(path))
        if status != 200 or not isinstance(data, dict):
            message = ((data or {}).get("error") or {}).get("message") if isinstance(data, dict) else ""
            return texts, f"{status}{': ' + message if message else ''}"
        texts.append((start, str(data.get("text") or "").strip()))
    return texts, None


def _post_audio(url, key, data, name):
    boundary = "----freeclaw" + base64.b16encode(os.urandom(8)).decode()
    parts = [f'--{boundary}\r\nContent-Disposition: form-data; name="model"\r\n\r\n{TRANSCRIBE_MODEL}\r\n'.encode(),
             f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="{name}"\r\n'
             f"Content-Type: audio/ogg\r\n\r\n".encode() + data + b"\r\n",
             f"--{boundary}--\r\n".encode()]
    req = urllib.request.Request(url, data=b"".join(parts), method="POST", headers={
        "Authorization": f"Bearer {key}", "Content-Type": f"multipart/form-data; boundary={boundary}"})
    try:
        with urllib.request.urlopen(req, timeout=300) as r:
            return r.status, json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.loads(e.read() or b"{}")
        except ValueError:
            return e.code, {}


def _openai():
    """(url, key) for transcribing: the OpenAI provider's key, or (None, None)."""
    try:
        import src.agent as agent
        import src.image_gen as image_gen
        key = image_gen.openai_key(agent.read_providers())
    except Exception:                                    # noqa: BLE001
        key = None
    return ("https://api.openai.com/v1", key) if key else (None, None)


def _slug(text):
    return re.sub(r"[^a-z0-9]+", "-", str(text or "").lower()).strip("-")[:50] or "video"


def run(args, files_dir, tool_text, post=None, ytdlp=None, previewer=None, work_root=None, transcriber=None):
    """Watch the video. Returns the tool's answer (a ToolText with pictures)."""
    if not ENABLED:
        return "Watching videos is switched off on this server for now."
    args = args if isinstance(args, dict) else {}
    source = str(args.get("source") or args.get("url") or args.get("path") or "").strip()
    if not source:
        return "Say which video: its link, or its path in their files."
    try:
        count = max(0, min(int(args.get("frames", DEFAULT_FRAMES)), MAX_FRAMES))
    except (TypeError, ValueError):
        count = DEFAULT_FRAMES
    want_text = args.get("transcript") is not False
    if not _busy.acquire(timeout=120):
        return "Two other videos are being watched on this server right now. Try again in a minute."
    # A scratch folder per video, private to this user, removed when done.
    root = work_root or os.environ.get("FC_VIDEO_TMP") or None
    if root:
        os.makedirs(root, exist_ok=True)
    workdir = tempfile.mkdtemp(prefix="video-", dir=root)
    try:
        return _watch(source, count, want_text, files_dir, tool_text, workdir,
                      post or _post_audio, ytdlp or _ytdlp, previewer or preview, transcriber or _openai)
    finally:
        shutil.rmtree(workdir, ignore_errors=True)
        _busy.release()


def _watch(source, count, want_text, files_dir, tool_text, workdir, post, ytdlp, previewer, transcriber):
    info, notes, pictures = {}, [], []
    media = None
    subs_text = None
    online = re.match(r"https?://", source, re.I) is not None

    if online:
        rc, out, err = ytdlp(["--skip-download", "--dump-single-json", "--no-simulate", "--write-subs", "--write-auto-subs",
                              "--sub-langs", "en.*,en,-live_chat", "--sub-format", "vtt",
                              "--write-thumbnail", "-o", "meta.%(ext)s", source], workdir)
        try:
            info = json.loads(out.strip().splitlines()[-1]) if rc == 0 and out.strip() else {}
        except (ValueError, IndexError):
            info = {}
        if not info:
            why = _why(err)
            p = previewer(source)
            text = [f"Couldn't fetch the video itself: {why}."]
            if p:
                text.append("What the site shows for the link:")
                for k in ("title", "author", "site", "description"):
                    if p.get(k):
                        text.append(f"  {k}: {p[k][:600]}")
                if p.get("thumbnail"):
                    jpg = _download_thumb(p["thumbnail"], workdir)
                    if jpg:
                        pictures.append(("thumbnail", jpg))
                        text.append("  The thumbnail is attached below.")
            text.append("No transcript or frames. If they need what's in it, ask them to send the video "
                        "file in the chat (it can be watched in full then), or look at the page in your "
                        "browser.")
            return _answer("\n".join(text), pictures, tool_text)
        sub_file = _pick_subs(workdir)
        if sub_file:
            with open(sub_file, encoding="utf-8", errors="replace") as f:
                subs_text = vtt_text(f.read())
        thumbs = [n for n in os.listdir(workdir) if n.startswith("meta.") and
                  n.rsplit(".", 1)[-1].lower() in ("jpg", "jpeg", "png", "webp", "image")]
        if thumbs:
            jpg = picture(workdir, thumbs[0])
            if jpg:
                pictures.append(("thumbnail", jpg))
        duration = info.get("duration")
        need_media = count > 0 or (want_text and not subs_text)
        if need_media and duration and duration > MAX_VIDEO_SECONDS:
            notes.append(f"It's {_clock(duration)} long, too long to download; only its details"
                         f"{' and captions' if subs_text else ''} are here.")
            need_media = False
        if need_media:
            fmt = ("b[height<=480]/b[height<=720]/w" if count > 0 else "ba/b[height<=480]/w")
            rc, _o, err = ytdlp(["-f", fmt, "-o", "media.%(ext)s", source], workdir)
            got = [n for n in os.listdir(workdir) if n.startswith("media.") and not n.endswith(".part")]
            if got:
                media = got[0]
            elif count > 0:
                rc, _o, err2 = ytdlp(["-f", "ba/wa", "-o", "media.%(ext)s", source], workdir)
                got = [n for n in os.listdir(workdir) if n.startswith("media.") and not n.endswith(".part")]
                media = got[0] if got else None
                if media:
                    notes.append("Only its sound could be downloaded, so there are no frames beyond the thumbnail.")
                else:
                    notes.append(f"The video itself couldn't be downloaded ({_why(err2 or err)}).")
            else:
                notes.append(f"The video itself couldn't be downloaded ({_why(err)}).")
    else:
        try:
            path = _resolve_file(files_dir, source)
        except Exception as e:                                   # noqa: BLE001 — UploadError and friends
            return f"{e}"
        if not path.lower().endswith(VIDEO_EXTS):
            return f"{os.path.basename(path)} doesn't look like a video or audio file."
        if os.path.getsize(path) > 2 * MAX_DOWNLOAD_BYTES:
            return f"{os.path.basename(path)} is too big to watch here ({os.path.getsize(path) // 2**20} MB)."
        media = "media" + os.path.splitext(path)[1].lower()
        shutil.copyfile(path, os.path.join(workdir, media))
        info = {"title": os.path.basename(path)}

    duration, has_video, has_audio, made = (None, False, False, [])
    if media:
        duration, has_video, has_audio, made = probe_details(workdir, media)
        if not has_video and not has_audio:
            notes.append("The file couldn't be read as a video.")
            media = None
    duration = duration or info.get("duration")

    if media and has_video and count > 0:
        for t, jpg in frames(workdir, media, duration, count):
            pictures.append((f"frame at {_clock(t)}", jpg))
    moves = motion_line(motion(workdir, media, duration)) if media and has_video else None

    transcript = None
    if want_text and subs_text:
        transcript = subs_text
        notes.append("What's said is from the site's captions (nothing to pay).")
    elif want_text and media and has_audio:
        url, key = transcriber()
        if not url:
            notes.append("No transcript: turning speech into text needs an OpenAI provider (Settings → "
                         "Providers, or Quick setup).")
        else:
            cap = min(duration or MAX_TRANSCRIBE_SECONDS, MAX_TRANSCRIBE_SECONDS)
            pieces = audio_pieces(workdir, media, cap)
            parts, error = _transcribe(pieces, post, url, key, cap)
            if parts:
                transcript = "\n".join(f"[{_clock(s)}] {t}" if len(parts) > 1 else t for s, t in parts if t)
                if not transcript.strip():
                    transcript = None
                    notes.append("No speech was found in it.")
            if error:
                notes.append(f"Transcribing stopped ({error}).")
            if duration and duration > MAX_TRANSCRIBE_SECONDS:
                notes.append(f"Only the first {MAX_TRANSCRIBE_SECONDS // 60} minutes were transcribed.")
    elif want_text and media and not has_audio:
        notes.append("It has no sound.")

    lines = []
    for label, key in (("Title", "title"), ("Channel", "uploader"), ("Site", "extractor_key"),
                       ("Posted", "upload_date"), ("Views", "view_count"), ("Likes", "like_count")):
        value = info.get(key)
        if key == "uploader":
            value = value or info.get("channel") or info.get("creator")
        if key == "upload_date" and isinstance(value, str) and len(value) == 8:
            value = f"{value[:4]}-{value[4:6]}-{value[6:]}"
        if value not in (None, ""):
            lines.append(f"{label}: {value}")
    if duration:
        lines.append(f"Length: {_clock(duration)}")
    lines += made
    if moves:
        lines.append(moves)
    if online:
        lines.append(f"Link: {info.get('webpage_url') or source}")
    desc = str(info.get("description") or "").strip()
    if desc:
        lines.append("Description: " + (desc[:1500] + ("…" if len(desc) > 1500 else "")))
    if transcript:
        if len(transcript) > TRANSCRIPT_IN_ANSWER:
            name = f"videos/{_slug(info.get('title'))}-{time.strftime('%Y%m%d-%H%M%S')}.txt"
            saved = _save(files_dir, name, transcript)
            lines.append(f"\nTranscript (the first {TRANSCRIPT_IN_ANSWER:,} characters; "
                         + (f"all of it is saved as {name}, read it with your file tools):"
                            if saved else "the rest couldn't be saved):"))
            lines.append(transcript[:TRANSCRIPT_IN_ANSWER] + "…")
        else:
            lines.append("\nTranscript:\n" + transcript)
    elif want_text:
        lines.append("\nNo transcript.")
    if pictures:
        notes.append("Attached below: " + ", ".join(label for label, _ in pictures) + ".")
    if notes:
        lines.append("\n" + " ".join(notes))
    return _answer("\n".join(lines), pictures, tool_text)


def _save(files_dir, rel, text):
    try:
        path = os.path.join(files_dir, rel)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            f.write(text)
        return True
    except OSError:
        return False


def _answer(text, pictures, tool_text):
    images = [f"data:image/jpeg;base64,{base64.b64encode(jpg).decode('ascii')}" for _l, jpg in pictures]
    return tool_text(text, images) if images else text


def install(agent, log=None):
    """watch_video in the file tools. Idempotent."""
    import functools
    if getattr(agent, "_fc_watch_video", False) or not ENABLED:
        return
    agent._fc_watch_video = True
    log = log or (lambda m: None)
    build = agent.build_file_tools
    run_tool = agent._run_tool

    @functools.wraps(build)
    def build_file_tools(*a, **kw):
        tools = build(*a, **kw)
        if any(t.get("function", {}).get("name") == TOOL_NAME for t in tools):
            return tools
        return tools + [TOOL]

    @functools.wraps(run_tool)
    def _run_tool(command_name, args_dict, *a, **kw):
        if command_name != TOOL_NAME:
            return run_tool(command_name, args_dict, *a, **kw)
        started = time.monotonic()
        try:
            import src.mcp_client as mcp_client
            out = run(args_dict, agent._sess().static_dir, mcp_client.ToolText)
            log(f"watched a video in {time.monotonic() - started:.0f}s")
            return out
        except Exception as e:                           # noqa: BLE001
            log(f"watch_video failed: {type(e).__name__}")
            return f"The video couldn't be watched ({type(e).__name__})."

    agent.build_file_tools = build_file_tools
    agent._run_tool = _run_tool
