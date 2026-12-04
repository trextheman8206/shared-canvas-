"""The files tool: everyday operations plus its safety rails, run inside a throwaway root folder."""
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.files import FileError, Files  # noqa: E402


def expect_error(fn, contains):
    try:
        fn()
    except FileError as e:
        assert contains in str(e), f"wrong error: {e}"
        return
    raise AssertionError(f"expected FileError containing {contains!r}")


def test_files():
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp) / "Desktop"
        root.mkdir()
        f = Files([str(root)])

        f.run("write_text", {"path": "notes/todo.txt", "content": "buy milk"})       # relative -> root
        assert (root / "notes" / "todo.txt").read_text() == "buy milk"
        expect_error(lambda: f.run("write_text", {"path": "notes/todo.txt", "content": "x"}), "already exists")
        f.run("write_text", {"path": "notes/todo.txt", "content": "eggs", "overwrite": True})
        assert f.run("read_text", {"path": str(root / "notes/todo.txt")})["content"] == "eggs"

        f.run("make_dir", {"path": "old stuff"})
        f.run("write_text", {"path": "old stuff/a.png", "content": "fake image"})
        listing = f.run("list", {"path": str(root)})
        assert [e["name"] for e in listing["entries"]] == ["notes", "old stuff"]  # folders first
        assert f.run("search", {"pattern": "*.png"})["matches"] == [str((root / "old stuff/a.png").resolve())]

        f.run("copy", {"path": "notes/todo.txt", "to": "old stuff"})
        f.run("move", {"path": "old stuff/todo.txt", "to": "renamed.txt"})
        assert (root / "renamed.txt").exists() and not (root / "old stuff/todo.txt").exists()

        out = f.run("delete", {"path": "old stuff"})                                    # -> Recycle Bin
        assert "Recycle Bin" in out["deleted"] and not (root / "old stuff").exists()

        # safety rails
        expect_error(lambda: f.run("read_text", {"path": str(Path(tmp) / "secret.txt")}), "outside the folders")
        expect_error(lambda: f.run("list", {"path": "../"}), "outside the folders")
        expect_error(lambda: f.run("delete", {"path": str(root)}), "refusing to change")
        expect_error(lambda: f.run("format_disk", {}), "unknown action")
    print("files tool: all checks pass")


if __name__ == "__main__":
    test_files()
