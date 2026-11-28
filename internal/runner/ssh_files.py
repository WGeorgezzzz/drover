"""One-shot, read-only POSIX workspace browser. Invoked over SSH with python3."""
import json
import mimetypes
import os
import re
import stat
import sys


def header(status, **fields):
    print(json.dumps(dict(status=status, **fields)), flush=True)


def metadata(**fields):
    header(200, data=fields)


def serve(root, subpath, media, requested_range):
    parts = subpath.split("/")
    if subpath.startswith("/") or ".." in parts or "\\" in subpath:
        raise ValueError("invalid workspace path")
    fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY)
    try:
        # Each lookup is relative to an already-open parent. Never follow a
        # link that another process could replace between a check and open.
        for part in filter(lambda p: p not in ("", "."), parts):
            child = os.open(part, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd)
            os.close(fd)
            fd = child
        info = os.fstat(fd)
        if stat.S_ISDIR(info.st_mode):
            with os.scandir(fd) as listing:
                entries = [dict(name=e.name, directory=e.is_dir(follow_symlinks=False)) for e in listing]
            metadata(kind="directory", entries=sorted(entries, key=lambda e: (not e["directory"], e["name"])))
            return
        if not stat.S_ISREG(info.st_mode):
            raise ValueError("regular files only")
        size = info.st_size
        mime = mimetypes.guess_type(subpath)[0] or ""
        if mime.startswith(("image/", "video/")):
            if media != "1":
                metadata(kind=mime.split("/")[0], size=size)
                return
            first, last = 0, size - 1
            if requested_range:
                match = re.fullmatch(r"bytes=(\d*)-(\d*)", requested_range)
                if not match or not any(match.groups()):
                    header(416, size=size)
                    return
                start, end = match.groups()
                first = int(start) if start else max(0, size - int(end))
                if start and end:
                    last = min(int(end), last)
                if first > last:
                    header(416, size=size)
                    return
            os.lseek(fd, first, os.SEEK_SET)
            length = last - first + 1
            header(206 if requested_range else 200, mime=mime, first=first, last=last, size=size, length=length)
            while length:
                block = os.read(fd, min(length, 65536))
                if not block:
                    break
                sys.stdout.buffer.write(block)
                length -= len(block)
            return
        data = os.read(fd, 128 * 1024)
        try:
            text = data.decode("utf-8-sig")
        except UnicodeDecodeError as err:
            if err.reason == "unexpected end of data" and len(data) < size:
                text = data[:err.start].decode("utf-8-sig")
            else:
                metadata(kind="binary", size=size)
                return
        if "\0" in text:
            metadata(kind="binary", size=size)
        else:
            metadata(kind="text", content=text, truncated=len(data) < size)
    finally:
        os.close(fd)


try:
    serve(*sys.argv[1:])
except (OSError, ValueError) as exc:
    header(403, error=str(exc))
