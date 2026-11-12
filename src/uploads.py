"""What a file is allowed to be on its way in, and what it is allowed to do
once it has landed.

Three separate things have to be true, and none of them substitutes for
another:

  * **It cannot be executed.** Every file written here gets mode 0600 — no
    execute bit for anybody, ever — and the hosted volume it lands on is
    mounted `noexec,nosuid,nodev`, so even a file that somehow acquired one
    could not be run. The permission bit is the application's promise; the
    mount option is the kernel's, and it holds for files the agent's own
    tools write as well as for uploads.

  * **It cannot be served as active content.** Storing a .html or a .svg is
    harmless; handing it back with `Content-Type: text/html` on the tenant's
    own origin is stored XSS. That half lives in Flask/main.py
    (`send_user_file`), because it is a property of the response, not of the
    bytes.

  * **It cannot cost more to accept than it did to send.** A 40KB zip that
    expands to 4GB, or a 12KB PNG that decodes to 60,000 x 60,000 pixels,
    fills the disk or the RAM of a box with 950MB of it. Declared sizes are
    attacker-controlled, so the archive checks below decompress with a hard
    ceiling rather than believing the central directory.

Nothing here rejects a file for being an odd *kind* of file. A subscriber's
agent has legitimate reasons to hold a .py, a .sh or a .desktop, and an
allowlist of "documents and images" would break that while adding nothing —
the three properties above are what make those files safe to keep, and they
do not depend on knowing what the file is for.
"""

import os
import re
import struct
import tarfile
import tempfile
import zipfile

from src.logging_setup import get_logger

logger = get_logger(__name__)

# Mode for everything this module writes. Not 0644: on the shared instance
# every account's files belong to the same uid, so group/other bits buy
# nothing and only widen what a second service on the box could read.
FILE_MODE = 0o600

# The bits that must never survive, wherever a file came from — the three
# execute bits plus setuid/setgid/sticky.
_FORBIDDEN_BITS = 0o7111

_DEFAULT_MAX_UPLOAD_MB = 32

# A decoded image this large is a memory bomb regardless of how small the
# file was. 50MP is ~200MB as RGBA — above any photo a person actually
# uploads and below what would take this box down.
MAX_IMAGE_PIXELS = 50_000_000

# Archive limits. The ratio and the absolute ceiling are both needed: the
# ratio catches the classic 42.zip shape, the ceiling catches a large archive
# of genuinely compressible data that would still fill a 50MB quota.
MAX_ARCHIVE_ENTRIES = 4096
MAX_ARCHIVE_RATIO = 120
MAX_ARCHIVE_EXPANDED = 512 * 1024 * 1024

_CHUNK = 64 * 1024


class RejectedUpload(Exception):
    """Refused, with a message meant for the person who sent the file."""

    def __init__(self, message, status=400):
        super().__init__(message)
        self.message = message
        self.status = status


def max_bytes():
    """The size ceiling, from FC_MAX_UPLOAD_MB. Also what Flask's
    MAX_CONTENT_LENGTH is set to, so an oversized body is refused while it is
    still on the wire instead of after it has been spooled."""
    raw = (os.environ.get("FC_MAX_UPLOAD_MB") or "").strip()
    mb = int(raw) if raw.isdigit() and int(raw) > 0 else _DEFAULT_MAX_UPLOAD_MB
    return mb * 1024 * 1024


# ── naming ───────────────────────────────────────────────────

# Stored names are generated (a uuid), so this only decides the suffix that
# rides along for the benefit of the file panel and the agent's tools. Kept
# deliberately narrow: one dot, alphanumerics, short. Anything else and the
# file simply has no extension, which costs nothing.
_EXT_RE = re.compile(r"^\.[A-Za-z0-9]{1,12}$")


def safe_extension(filename):
    ext = os.path.splitext(filename or "")[1]
    return ext.lower() if _EXT_RE.match(ext) else ""


def safe_display_name(filename):
    """The original name, as it is safe to echo back and store in the
    conversation. Path separators out (it is a name, never a path), control
    characters out, and bounded — a browser will happily send a 4KB filename."""
    name = os.path.basename((filename or "").replace("\\", "/")).strip()
    name = "".join(ch for ch in name if ch.isprintable() and ch != "\x00")
    return name[:200] or "upload"


# ── what the bytes actually are ──────────────────────────────

# Sniffed from the leading bytes, never from the extension. A zip bomb
# renamed .txt is still a zip bomb, and this is what makes the archive checks
# below run on it anyway.
_MAGIC = (
    (b"\x89PNG\r\n\x1a\n", "png"),
    (b"\xff\xd8\xff", "jpeg"),
    (b"GIF87a", "gif"),
    (b"GIF89a", "gif"),
    (b"BM", "bmp"),
    (b"PK\x03\x04", "zip"),
    (b"PK\x05\x06", "zip"),          # empty archive
    (b"PK\x07\x08", "zip"),          # spanned
    (b"\x1f\x8b", "gzip"),
    (b"BZh", "bzip2"),
    (b"\xfd7zXZ\x00", "xz"),
    (b"7z\xbc\xaf\x27\x1c", "7z"),
    (b"Rar!\x1a\x07", "rar"),
    (b"%PDF-", "pdf"),
    (b"\x00\x00\x01\x00", "ico"),
)

_IMAGE_KINDS = {"png", "jpeg", "gif", "bmp", "webp", "ico"}

# Extensions whose whole point is to be one of the kinds above. A mismatch
# here is either a corrupted file or a deliberate mislabel, and both are
# worth refusing — the file panel decides "image" by extension, so a .png
# that is not a PNG is a decoder fed bytes it never agreed to parse.
_EXT_KIND = {
    ".png": "png", ".jpg": "jpeg", ".jpeg": "jpeg", ".gif": "gif",
    ".bmp": "bmp", ".webp": "webp", ".ico": "ico", ".pdf": "pdf",
    ".zip": "zip", ".gz": "gzip", ".tgz": "gzip", ".bz2": "bzip2",
    ".xz": "xz", ".7z": "7z", ".rar": "rar",
}

# Zip containers with a document's name on them. They are inspected as zips
# (they are), but a mismatch is not reported as "not a zip".
_ZIP_DOCUMENTS = {".docx", ".xlsx", ".pptx", ".odt", ".ods", ".odp",
                  ".epub", ".jar", ".apk", ".kra", ".xpi"}


def sniff(head):
    """The kind these leading bytes claim to be, or None."""
    for magic, kind in _MAGIC:
        if head.startswith(magic):
            return kind
    if head[:4] == b"RIFF" and head[8:12] == b"WEBP":
        return "webp"
    return None


# ── images ───────────────────────────────────────────────────

def _png_size(head):
    if len(head) < 24:
        return None
    return struct.unpack(">II", head[16:24])


def _gif_size(head):
    if len(head) < 10:
        return None
    return struct.unpack("<HH", head[6:10])


def _bmp_size(head):
    if len(head) < 26:
        return None
    w, h = struct.unpack("<ii", head[18:26])
    return abs(w), abs(h)


def _jpeg_size(path):
    """Walk the JPEG markers to the first SOF segment.

    Done by hand rather than by opening the file, because the whole point is
    to learn the dimensions *before* anything allocates a buffer for them."""
    try:
        with open(path, "rb") as f:
            if f.read(2) != b"\xff\xd8":
                return None
            while True:
                byte = f.read(1)
                while byte and byte != b"\xff":
                    byte = f.read(1)
                while byte == b"\xff":
                    byte = f.read(1)
                if not byte:
                    return None
                marker = byte[0]
                if marker in (0xD8, 0x01) or 0xD0 <= marker <= 0xD7:
                    continue
                length_bytes = f.read(2)
                if len(length_bytes) < 2:
                    return None
                length = struct.unpack(">H", length_bytes)[0]
                # SOF0..SOF15, minus the four that are not frame headers.
                if 0xC0 <= marker <= 0xCF and marker not in (0xC4, 0xC8, 0xCC):
                    data = f.read(5)
                    if len(data) < 5:
                        return None
                    h, w = struct.unpack(">HH", data[1:5])
                    return w, h
                f.seek(length - 2, os.SEEK_CUR)
    except (OSError, struct.error):
        return None


def _check_image(path, kind, head):
    """Refuse an image that is corrupt, truncated, or a decompression bomb.

    Two passes on purpose. The cheap one reads the dimensions straight out of
    the header and refuses anything over MAX_IMAGE_PIXELS *without decoding
    it* — which is the only order that helps, since decoding is the attack.
    The second pass hands the file to Pillow, which is the only thing that
    actually knows whether the pixel data behind that header is intact.
    Pillow is optional: a self-hosted install without it still gets the
    header checks and the size ceiling, just not "is it truncated"."""
    size = None
    if kind == "png":
        size = _png_size(head)
    elif kind == "gif":
        size = _gif_size(head)
    elif kind == "bmp":
        size = _bmp_size(head)
    elif kind == "jpeg":
        size = _jpeg_size(path)

    if size:
        width, height = size
        if width <= 0 or height <= 0:
            raise RejectedUpload("That image's header is corrupt — it reports "
                                 "no width or height.")
        if width * height > MAX_IMAGE_PIXELS:
            raise RejectedUpload(
                f"That image decodes to {width}x{height} pixels, which is far "
                "larger than anything this will display. It was refused "
                "because opening it would use hundreds of megabytes of memory.")

    try:
        from PIL import Image
    except ImportError:
        return

    Image.MAX_IMAGE_PIXELS = MAX_IMAGE_PIXELS
    try:
        with Image.open(path) as img:
            img.verify()                  # structure only; consumes the file
        with Image.open(path) as img:
            if img.width * img.height > MAX_IMAGE_PIXELS:
                raise RejectedUpload(
                    f"That image decodes to {img.width}x{img.height} pixels, "
                    "which is too large to open safely.")
            # verify() checks the container and stops. Only load() walks the
            # compressed pixel data, which is where truncation actually shows
            # up — a half-transferred PNG passes verify() and fails here.
            img.load()
    except RejectedUpload:
        raise
    except Exception as e:                # noqa: BLE001 — every decoder error
        raise RejectedUpload(
            f"That file is named like an image but could not be opened as one "
            f"({type(e).__name__}). It is probably corrupt or incomplete.")


# ── archives ─────────────────────────────────────────────────

def _expansion_ceiling(compressed):
    """How many bytes this archive is allowed to expand to."""
    return min(MAX_ARCHIVE_EXPANDED, max(64 * 1024 * 1024,
                                         compressed * MAX_ARCHIVE_RATIO))


def _bomb(expanded, compressed):
    ratio = expanded // max(compressed, 1)
    return RejectedUpload(
        f"That archive expands to at least {expanded // (1024 * 1024)}MB from "
        f"{max(compressed // 1024, 1)}KB (about {ratio}x). It was refused as a "
        "decompression bomb.")


def _check_zip(path, compressed):
    ceiling = _expansion_ceiling(compressed)
    try:
        with zipfile.ZipFile(path) as zf:
            infos = zf.infolist()
            if len(infos) > MAX_ARCHIVE_ENTRIES:
                raise RejectedUpload(
                    f"That archive holds {len(infos)} entries, more than the "
                    f"{MAX_ARCHIVE_ENTRIES} allowed.")
            for info in infos:
                # Members are never extracted here, but a name that escapes
                # the archive root is a Zip Slip waiting for whatever *does*
                # extract it later — the agent's own tools, or the subscriber
                # on their laptop. Refusing it at the door is the only place
                # that protects both.
                name = info.filename.replace("\\", "/")
                if name.startswith("/") or ".." in name.split("/"):
                    raise RejectedUpload(
                        f"That archive contains an entry with a path that "
                        f"escapes it ({info.filename!r}).")
                if info.flag_bits & 0x1:
                    raise RejectedUpload(
                        "That archive is encrypted, so its contents cannot be "
                        "checked for a decompression bomb. Unencrypted "
                        "archives are accepted.")

            # The declared sizes come first because they are free, and a naive
            # bomb is caught right here.
            declared = sum(i.file_size for i in infos)
            if declared > ceiling:
                raise _bomb(declared, compressed)

            # Then the sizes are verified, because the central directory is
            # attacker-controlled: a bomb can simply declare 1KB per member.
            # Reading with a running total is the check that cannot be lied to.
            total = 0
            for info in infos:
                if info.is_dir():
                    continue
                with zf.open(info) as member:
                    while True:
                        chunk = member.read(_CHUNK)
                        if not chunk:
                            break
                        total += len(chunk)
                        if total > ceiling:
                            raise _bomb(total, compressed)
    except RejectedUpload:
        raise
    except zipfile.BadZipFile:
        raise RejectedUpload("That file is not a readable archive — it looks "
                             "corrupt or incomplete.")
    except (OSError, EOFError, ValueError) as e:
        raise RejectedUpload(f"That archive could not be read ({type(e).__name__}).")


def _check_stream_archive(path, kind, compressed):
    """gzip / bzip2 / xz, which have no index to consult — the only way to
    know how big they are is to decompress them, with a hand on the tap.

    The raw decompression goes first and is not optional. Asking tarfile about
    it first looks tidier and is wrong: a bomb made of zero bytes *is* a valid
    empty tar (a run of NUL blocks is how a tar says "the end"), so tarfile
    reports nought members, and 200MB of zeros sails through. The byte counter
    below cannot be talked out of it, whatever shape the payload claims to be.

    The tar walk still happens afterwards, for the thing the byte counter has
    no opinion on: a member whose path escapes the archive."""
    ceiling = _expansion_ceiling(compressed)
    module = __import__({"gzip": "gzip", "bzip2": "bz2", "xz": "lzma"}[kind])
    try:
        with module.open(path, "rb") as stream:
            total = 0
            while True:
                chunk = stream.read(_CHUNK)
                if not chunk:
                    break
                total += len(chunk)
                if total > ceiling:
                    raise _bomb(total, compressed)
    except RejectedUpload:
        raise
    except Exception as e:                # noqa: BLE001 — every codec's own
        raise RejectedUpload(
            f"That compressed file could not be read ({type(e).__name__}) — it "
            "looks corrupt or incomplete.")

    mode = {"gzip": "r:gz", "bzip2": "r:bz2", "xz": "r:xz"}[kind]
    try:
        with tarfile.open(path, mode) as tf:
            entries = 0
            for member in tf:
                entries += 1
                if entries > MAX_ARCHIVE_ENTRIES:
                    raise RejectedUpload(
                        f"That archive holds more than {MAX_ARCHIVE_ENTRIES} "
                        "entries.")
                name = member.name.replace("\\", "/")
                if name.startswith("/") or ".." in name.split("/"):
                    raise RejectedUpload(
                        f"That archive contains an entry with a path that "
                        f"escapes it ({member.name!r}).")
    except RejectedUpload:
        raise
    except (tarfile.TarError, OSError, EOFError, ValueError):
        pass          # not a tar, just a compressed file — already bounded


def _check_tar(path, compressed):
    try:
        if not tarfile.is_tarfile(path):
            return
    except (OSError, ValueError):
        return
    ceiling = _expansion_ceiling(compressed)
    try:
        with tarfile.open(path, "r:") as tf:
            total, entries = 0, 0
            for member in tf:
                entries += 1
                if entries > MAX_ARCHIVE_ENTRIES:
                    raise RejectedUpload(
                        f"That archive holds more than {MAX_ARCHIVE_ENTRIES} "
                        "entries.")
                name = member.name.replace("\\", "/")
                if name.startswith("/") or ".." in name.split("/"):
                    raise RejectedUpload(
                        f"That archive contains an entry with a path that "
                        f"escapes it ({member.name!r}).")
                total += member.size if member.isfile() else 0
                if total > ceiling:
                    raise _bomb(total, compressed)
    except RejectedUpload:
        raise
    except (tarfile.TarError, OSError, EOFError, ValueError):
        raise RejectedUpload("That archive could not be read — it looks "
                             "corrupt or incomplete.")


# ── the check, and the write ─────────────────────────────────

def inspect(path, ext):
    """Everything that can be decided from the file on disk. Raises
    RejectedUpload, or returns quietly."""
    size = os.path.getsize(path)
    if size == 0:
        raise RejectedUpload("That file is empty.")

    with open(path, "rb") as f:
        head = f.read(4096)

    kind = sniff(head)
    declared = _EXT_KIND.get(ext)

    # A name that promises one of the kinds we can recognise, over bytes that
    # are something else. Not pedantry: the file panel and the agent both act
    # on the extension, and "it is not what it says it is" is the shape of
    # most of what gets uploaded to a place like this on purpose.
    #
    # Two exceptions, both things people upload every day by accident. A PDF's
    # header may sit a little way in (the format allows up to 1024 bytes ahead
    # of it; plenty start with a blank line or a byte-order mark). And one
    # kind of picture named as another (a PNG a website saved as .jpg, a WebP
    # a phone called .jpeg): whatever opens a picture goes by its bytes, and
    # it is checked below as what it really is.
    if kind is None and declared == "pdf" and b"%PDF-" in head[:1024]:
        kind = "pdf"
    mislabelled_image = kind in _IMAGE_KINDS and declared in _IMAGE_KINDS
    if declared and kind != declared and not mislabelled_image:
        # .tgz and .gz both map to gzip but a plain .tar.gz named .tgz is
        # fine; only report a mismatch when we positively identified something.
        what = f"a {kind} file" if kind else "not a recognisable one"
        raise RejectedUpload(
            f"That file is named {ext} but its contents are {what}. It was "
            "refused because something downstream would try to open it as a "
            f"{declared}.")

    if kind in _IMAGE_KINDS:
        _check_image(path, kind, head)
    elif kind == "zip" or ext in _ZIP_DOCUMENTS:
        _check_zip(path, size)
    elif kind in ("gzip", "bzip2", "xz"):
        _check_stream_archive(path, kind, size)
    elif ext == ".tar":
        _check_tar(path, size)
    elif kind in ("7z", "rar"):
        # Neither format is in the standard library, so there is no honest way
        # to bound what they expand to. The size ceiling still applies, and
        # nothing on this box will ever unpack them on its own.
        logger.info("Stored a %s archive without expansion checks (no stdlib "
                    "reader): %s", kind, os.path.basename(path))


def harden(path):
    """Strip every execute/setuid bit from one path and pin it to FILE_MODE."""
    os.chmod(path, FILE_MODE)


def harden_tree(root):
    """Take the execute and setuid bits off every regular file under `root`.

    Belt to the mount's braces, and the thing that fixes files written before
    any of this existed. Directories keep their execute bit — on a directory
    it means "may be entered", which is not the bit anybody is worried about.

    Returns the number of files it had to change, so a caller can log it."""
    fixed = 0
    for dirpath, _dirnames, filenames in os.walk(root):
        for name in filenames:
            full = os.path.join(dirpath, name)
            try:
                if os.path.islink(full):
                    continue
                mode = os.stat(full).st_mode & 0o7777
                if mode & _FORBIDDEN_BITS:
                    os.chmod(full, mode & ~_FORBIDDEN_BITS)
                    fixed += 1
            except OSError:
                continue
    return fixed


def store(stream, filename, dest_dir):
    """Spool an upload into `dest_dir`, check it, and return its stored name.

    Written to a temporary file in the destination directory and renamed into
    place only once every check has passed, so a rejected upload never exists
    under a name anything else could pick up, and a half-written one is never
    visible at all. The mode is set on the file descriptor before a single
    byte is written — not after — because "created 0644, chmod'd 0600" has a
    window in it, however short."""
    import uuid

    ext = safe_extension(filename)
    cap = max_bytes()
    os.makedirs(dest_dir, exist_ok=True)

    fd, tmp = tempfile.mkstemp(dir=dest_dir, prefix=".incoming-")
    try:
        try:
            os.fchmod(fd, FILE_MODE)
        except BaseException:
            os.close(fd)
            raise
        total = 0
        with os.fdopen(fd, "wb") as out:
            while True:
                chunk = stream.read(_CHUNK)
                if not chunk:
                    break
                total += len(chunk)
                if total > cap:
                    raise RejectedUpload(
                        f"That file is larger than the {cap // (1024 * 1024)}MB "
                        "upload limit.", status=413)
                out.write(chunk)

        inspect(tmp, ext)

        safe_name = uuid.uuid4().hex + ext
        dest = os.path.join(dest_dir, safe_name)
        os.rename(tmp, dest)
        harden(dest)
        return safe_name, total
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
