"""Read macOS Finder tags (colour labels) from the file's extended attributes."""
import ctypes
import ctypes.util
import plistlib
import sys

_XATTR = "com.apple.metadata:_kMDItemUserTags"

# Finder colour indices -> name
COLORS = {1: "gray", 2: "green", 3: "purple", 4: "blue", 5: "yellow", 6: "red", 7: "orange"}

_libc = None
if sys.platform == "darwin":
    _libc = ctypes.CDLL(ctypes.util.find_library("c"), use_errno=True)
    _libc.getxattr.argtypes = [ctypes.c_char_p, ctypes.c_char_p, ctypes.c_void_p,
                               ctypes.c_size_t, ctypes.c_uint32, ctypes.c_int]
    _libc.getxattr.restype = ctypes.c_ssize_t


def parse_tags(raw):
    """Decode the xattr plist bytes into [{name, color}, …] (color is None if uncoloured)."""
    try:
        items = plistlib.loads(raw)
    except Exception:
        return []
    tags = []
    for item in items if isinstance(items, list) else []:
        name, _, idx = str(item).partition("\n")
        tags.append({"name": name, "color": COLORS.get(int(idx)) if idx.isdigit() else None})
    return tags


def get_tags(path):
    """Finder tags of `path`; [] on non-macOS, missing xattr, or any error."""
    if _libc is None:
        return []
    p = str(path).encode()
    name = _XATTR.encode()
    size = _libc.getxattr(p, name, None, 0, 0, 0)
    if size <= 0:
        return []
    buf = ctypes.create_string_buffer(size)
    n = _libc.getxattr(p, name, buf, size, 0, 0)
    return parse_tags(buf.raw[:n]) if n > 0 else []
