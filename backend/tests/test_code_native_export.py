import io
import os
import shutil
import zipfile

import pytest

from app.code_native_export import MAX_HTML_BYTES, NativeExportError, _sdk_parts, build_native


HTML = "<!doctype html><meta charset=utf-8><title>Shared Canvas fixture</title><main>Fixture only</main>"


def test_rejects_unsupported_empty_and_oversized_export():
    with pytest.raises(NativeExportError, match="Expected EXE or APK"):
        build_native(HTML, "Title", "msi")
    with pytest.raises(NativeExportError, match="nonempty"):
        build_native(" ", "Title", "apk")
    with pytest.raises(NativeExportError, match="12 MB"):
        build_native("X" * (MAX_HTML_BYTES + 1), "Title", "exe")


@pytest.mark.skipif(os.name != "nt", reason="requires Windows")
def test_exe_embeds_html_in_real_pe_executable():
    output = build_native(HTML, "Test", "exe")
    offset = int.from_bytes(output[60:64], "little")
    assert output[:2] == b"MZ" and output[offset:offset + 4] == b"PE\0\0"
    assert HTML.encode() in output


def test_apk_is_signed_and_contains_html_and_dex():
    try:
        _sdk_parts()
    except NativeExportError:
        pytest.skip("Android build tools not available")
    if not os.environ.get("JAVA_HOME") and not shutil.which("javac"):
        pytest.skip("JDK not available")
    output = build_native(HTML, 'Special <test> & label', "apk")
    with zipfile.ZipFile(io.BytesIO(output)) as archive:
        assert archive.testzip() is None
        assert archive.read("assets/index.html") == HTML.encode()
        assert archive.read("classes.dex").startswith(b"dex\n")
        assert "AndroidManifest.xml" in archive.namelist()
    assert b"APK Sig Block 42" in output

