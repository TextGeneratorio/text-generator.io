import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def assert_asset(html: str, path: str) -> None:
    """The page references `path` same-origin with a ?v= cache key, and the file exists."""
    assert re.search(r"""["']""" + re.escape(path) + r"""\?v=[\w.-]+["']""", html), f"no versioned reference to {path}"
    assert (ROOT / path.lstrip("/")).is_file(), f"{path} is referenced but missing on disk"
