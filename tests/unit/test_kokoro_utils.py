import ast
import re
import types
from pathlib import Path

# Load only the text-normalization helpers to avoid torch and phonemizer
SOURCE = Path("questions/inference_server/kokoro.py")
WANTED = {"split_num", "flip_money", "point_num", "normalize_text"}
tree = ast.parse(SOURCE.read_text())
tree.body = [n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name in WANTED]
assert {n.name for n in tree.body} == WANTED
mod = types.ModuleType("kokoro_utils")
mod.re = re
exec(compile(tree, str(SOURCE), "exec"), mod.__dict__)


def test_split_num_year():
    match = re.match(r"\d+", "2023")
    assert mod.split_num(match) == "20 23"


def test_split_num_time():
    match = re.match(r"[0-9:]+", "12:05")
    assert mod.split_num(match) == "12 oh 5"


def test_flip_money_dollars():
    match = re.match(r"[$£]\d+(?:\.\d+)?", "$2.50")
    assert mod.flip_money(match) == "2 dollars and 50 cents"


def test_point_num_simple():
    match = re.match(r"\d*\.\d+", "3.14")
    assert mod.point_num(match) == "3 point 1 4"


def test_normalize_text_strips_special_characters():
    """Test that asterisks and other special formatting chars are stripped."""
    assert "*" not in mod.normalize_text("This is *bold* text")
    assert "_" not in mod.normalize_text("This is _italic_ text")
    assert "~" not in mod.normalize_text("This is ~~strikethrough~~ text")
    assert "`" not in mod.normalize_text("This is `code` text")
    # The actual text content should remain
    result = mod.normalize_text("Hello *world* and _friends_!")
    assert "Hello" in result
    assert "world" in result
    assert "friends" in result
