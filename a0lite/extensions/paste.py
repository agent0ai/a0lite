"""Pastes: long text and images enter the input as short markers, and reach the model in full.

`[Pasted 12kb: Hello…]` stands for pasted text, `[Image]` for an image from the clipboard, which is kept as a
file of the chat. A marker is deleted as one piece.
"""

import base64
import re
import subprocess
import sys
import tempfile
from pathlib import Path

from core.extensions import Call, after, before, extensible

from . import chat
from . import input as box

LONG = (1000, 10)  # pasted text with more characters or more lines than this is collapsed
CLIPBOARD = [  # commands that write the image in the clipboard to stdout as PNG; the first that does is used
    ["wl-paste", "--type", "image/png"],
    ["xclip", "-selection", "clipboard", "-target", "image/png", "-out"],
]
MAC_CLIPBOARD = """
on run argv
    set png to the clipboard as «class PNGf»
    set output to open for access (POSIX file (item 1 of argv)) with write permission
    write png to output
    close access output
end run
"""
pastes: dict[str, str | Path] = {}  # marker -> the pasted text, or the file of an image

box.KEYS["\x16"] = "paste"  # Ctrl+V
box.KEYS["\x1b[200~\x1b[201~"] = "paste"  # a terminal paste that carries no text


def preview(text: str, limit: int = 25) -> str:
    """One printable line. Stop as soon as the preview needs an ellipsis."""
    start = ""
    for char in text:
        if char == " " or not char.isprintable():
            if start and not start.endswith(" "):
                start += " "
        elif len(start) >= limit:
            return start[:limit - 1].rstrip() + "…"
        else:
            start += char
    return start.rstrip()


def markers() -> re.Pattern:
    """Match whole markers literally: a preview can itself contain brackets."""
    labels = "|".join(map(re.escape, pastes))
    return re.compile(f"({labels})" if labels else r"(?!)")


def mark(paste: str | Path) -> str:
    """Keep a paste and return the marker that stands for it, numbered from the second of its kind on:
    every further image, and every further text of the same size."""
    label = f"Pasted {max(1, len(paste.encode()) // 1024)}kb" if isinstance(paste, str) else "Image"
    number = 1
    for marker, other in pastes.items():
        if other == paste:
            return marker
        if marker.startswith(f"[{label}"):
            number += 1
    if number > 1:
        label += f" #{number}"
    if isinstance(paste, str) and (start := preview(paste)):
        label += f": {start}"
    marker = f"[{label}]"
    pastes[marker] = paste
    return marker


def picture(media: str, data: bytes) -> dict:
    """An image as a content part for the model."""
    return {"type": "image_url", "image_url": {"url": f"data:{media};base64,{base64.b64encode(data).decode()}"}}


def _mac_clipboard() -> bytes:
    # AppleScript cannot open /dev/stdout when it points to a pipe.
    with tempfile.TemporaryDirectory() as folder:
        image = Path(folder) / "clipboard.png"
        subprocess.run(["/usr/bin/osascript", "-e", MAC_CLIPBOARD, str(image)], capture_output=True, check=True, timeout=5)
        return image.read_bytes()


@extensible
def clipboard_image() -> bytes | None:
    if sys.platform == "darwin":
        try:
            found = _mac_clipboard()
        except (OSError, subprocess.SubprocessError):
            return None
        return found if found.startswith(b"\x89PNG") else None
    for command in CLIPBOARD:
        try:
            found = subprocess.run(command, capture_output=True, timeout=5).stdout
        except (OSError, subprocess.TimeoutExpired):
            continue
        if found.startswith(b"\x89PNG"):
            return found
    return None


@extensible
def upload(image: bytes) -> Path:
    """Keep a pasted image as a file in `uploads` of the chat's folder, where the agent finds it."""
    folder = chat.folder() / "uploads"
    folder.mkdir(parents=True, exist_ok=True)
    file = folder / f"{len(list(folder.iterdir())) + 1}.png"
    file.write_bytes(image)
    return file


def shorten(text: str) -> str:
    return mark(text) if len(text) > LONG[0] or text.count("\n") > LONG[1] else text


@extensible
def expand_text(text: str) -> str:
    """Resolve text pastes before saving or editing input, leaving image markers alone."""
    def replace(match):
        value = pastes.get(match[0])
        return value if isinstance(value, str) else match[0]

    return markers().sub(replace, text)


@before("extensions.input.insert")
def collapse(call: Call) -> None:
    """Pasted text that is long goes in as a marker."""
    target, text = call.args
    if not target.label:  # dialogs take what is pasted as it is
        call.args = (target, shorten(text))


@box.on("paste")
def image(target: box.Box, key: str) -> bool:
    """Take an image from the clipboard in the session input."""
    if not target.label and (found := clipboard_image()):
        box.insert(target, mark(upload(found)))
    return True


@box.on("backspace")
@box.on("delete")
def remove(target: box.Box, key: str) -> bool:
    """Backspace behind a marker and Delete ahead of one remove all of it."""
    for found in markers().finditer(target.text) if target.anchor is None else ():
        if target.cursor == (found.end() if key == "backspace" else found.start()):
            target.edit(found.start(), found.end())
            return True
    return False


@after("extensions.agent.content")
def expand(call: Call) -> None:
    """The model gets pasted text in place of its marker, and for an image the marker with its file,
    `[Image <path>]`, and the image right behind it, once."""
    parts, sent = [""], set()
    for piece in markers().split(call.result):
        paste = pastes.get(piece, piece)
        if isinstance(paste, str):
            parts[-1] += paste
            continue
        parts[-1] += f"[Image {paste}]"
        if paste not in sent:
            sent.add(paste)
            parts += [picture("image/png", paste.read_bytes()), ""]
    if len(parts) > 1:
        call.result = [part if isinstance(part, dict) else {"type": "text", "text": part} for part in parts if part]
    else:
        call.result = parts[0]
