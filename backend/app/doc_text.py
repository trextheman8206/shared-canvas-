"""The words in any document or picture, for Notebook sources, the Files preview and the AI's file reading.

- PDF, Word, PowerPoint, Excel, EPUB and more: Microsoft's MarkItDown (MIT), which keeps headings and tables.
- Pictures of text, and scanned PDFs (pages that are only pictures): the text reader built into Windows (Windows.Media.Ocr,
  the same one PowerToys' Text Extractor uses). Nothing to download, and it runs on this laptop.
"""
from __future__ import annotations

import subprocess
import sys
import tempfile
from pathlib import Path

DOCS = {".pdf", ".docx", ".pptx", ".xlsx", ".xls", ".epub", ".html", ".htm", ".csv", ".json", ".xml", ".msg", ".ipynb"}
PICTURES = {".png", ".jpg", ".jpeg", ".bmp", ".gif", ".tif", ".tiff", ".webp"}
MAX_CHARS = 400_000
OCR_PAGES = 30  # a scanned PDF longer than this is read up to here
NO_WINDOW = 0x08000000

# One PowerShell script for both: the Windows text reader on a picture, or on each page of a PDF that Windows draws itself.
OCR_SCRIPT = r"""
param([string]$Path, [string]$Mode, [int]$Pages)
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Runtime.WindowsRuntime
$asTask = ([System.WindowsRuntimeSystemExtensions].GetMethods() | ? { $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1' })[0]
$asAction = ([System.WindowsRuntimeSystemExtensions].GetMethods() | ? { $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncAction' })[0]
function Await($op, $type) { $t = $asTask.MakeGenericMethod($type).Invoke($null, @($op)); $t.Wait(-1) | Out-Null; $t.Result }
function AwaitAction($op) { $t = $asAction.Invoke($null, @($op)); $t.Wait(-1) | Out-Null }
[Windows.Storage.StorageFile, Windows.Storage, ContentType = WindowsRuntime] | Out-Null
[Windows.Media.Ocr.OcrEngine, Windows.Foundation, ContentType = WindowsRuntime] | Out-Null
[Windows.Graphics.Imaging.BitmapDecoder, Windows.Graphics, ContentType = WindowsRuntime] | Out-Null
[Windows.Data.Pdf.PdfDocument, Windows.Data.Pdf, ContentType = WindowsRuntime] | Out-Null
[Windows.Storage.Streams.InMemoryRandomAccessStream, Windows.Storage.Streams, ContentType = WindowsRuntime] | Out-Null
$engine = [Windows.Media.Ocr.OcrEngine]::TryCreateFromUserProfileLanguages()
if (-not $engine) { throw 'No Windows text reader for your language is installed.' }
function Read-Stream($stream) {
  $decoder = Await ([Windows.Graphics.Imaging.BitmapDecoder]::CreateAsync($stream)) ([Windows.Graphics.Imaging.BitmapDecoder])
  $bitmap = Await ($decoder.GetSoftwareBitmapAsync()) ([Windows.Graphics.Imaging.SoftwareBitmap])
  $result = Await ($engine.RecognizeAsync($bitmap)) ([Windows.Media.Ocr.OcrResult])
  ($result.Lines | % { $_.Text }) -join "`n"
}
$file = Await ([Windows.Storage.StorageFile]::GetFileFromPathAsync($Path)) ([Windows.Storage.StorageFile])
[Console]::OutputEncoding = [Text.Encoding]::UTF8
if ($Mode -eq 'pdf') {
  $doc = Await ([Windows.Data.Pdf.PdfDocument]::LoadFromFileAsync($file)) ([Windows.Data.Pdf.PdfDocument])
  $count = [Math]::Min([int]$doc.PageCount, $Pages)
  for ($i = 0; $i -lt $count; $i++) {
    $page = $doc.GetPage($i)
    $out = New-Object Windows.Storage.Streams.InMemoryRandomAccessStream
    $opts = New-Object Windows.Data.Pdf.PdfPageRenderOptions
    $opts.DestinationWidth = [uint32][Math]::Min(2000, $page.Size.Width * 2)
    AwaitAction ($page.RenderToStreamAsync($out, $opts))
    "--- page $($i + 1) ---"
    Read-Stream $out
  }
} else {
  $stream = Await ($file.OpenAsync([Windows.Storage.FileAccessMode]::Read)) ([Windows.Storage.Streams.IRandomAccessStream])
  Read-Stream $stream
}
"""


class DocError(Exception):
    pass


# The same Windows text reader, kept running: pictures go in one per line, their words come back one per line. Starting
# PowerShell takes about a second; a running one reads a window's picture in a fraction of that (screen memory uses it).
OCR_LOOP = OCR_SCRIPT.split("$file = Await")[0].replace("param([string]$Path, [string]$Mode, [int]$Pages)", "") + r"""
[Console]::OutputEncoding = [Text.Encoding]::UTF8
while ($null -ne ($line = [Console]::In.ReadLine())) {
  try {
    $file = Await ([Windows.Storage.StorageFile]::GetFileFromPathAsync($line)) ([Windows.Storage.StorageFile])
    $stream = Await ($file.OpenAsync([Windows.Storage.FileAccessMode]::Read)) ([Windows.Storage.Streams.IRandomAccessStream])
    $text = Read-Stream $stream
    $stream.Dispose()
    [Console]::Out.WriteLine('OK ' + [Convert]::ToBase64String([Text.Encoding]::UTF8.GetBytes([string]$text)))
  } catch { [Console]::Out.WriteLine('ERR ' + ($_.Exception.Message -replace "`r?`n", ' ')) }
  [Console]::Out.Flush()
}
"""


class OcrWorker:
    """One PowerShell reading pictures for as long as it's needed; it closes itself after a few idle minutes."""
    IDLE = 300

    def __init__(self) -> None:
        import threading
        self._proc = None
        self._lock = threading.Lock()
        self._used = 0.0
        self._script = None

    def _start(self):
        if self._proc and self._proc.poll() is None:
            return self._proc
        with tempfile.NamedTemporaryFile("w", suffix=".ps1", delete=False, encoding="utf-8-sig") as f:
            f.write(OCR_LOOP)
            self._script = f.name
        self._proc = subprocess.Popen(["powershell", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", self._script],
                                      stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                      text=True, encoding="utf-8", errors="replace", creationflags=NO_WINDOW, bufsize=1)
        return self._proc

    def read(self, path: Path) -> str:
        import base64
        import time
        if sys.platform != "win32":
            raise DocError("Reading text from pictures needs Windows.")
        with self._lock:
            proc = self._start()
            try:
                proc.stdin.write(str(Path(path).resolve()) + "\n")
                proc.stdin.flush()
                line = proc.stdout.readline().strip()
            except OSError as e:
                self.stop()
                raise DocError(f"The Windows text reader stopped ({e})") from None
            self._used = time.monotonic()
        if line.startswith("OK "):
            return base64.b64decode(line[3:]).decode("utf-8", "replace").strip()
        if not line:
            self.stop()
            raise DocError("The Windows text reader stopped.")
        raise DocError("Windows couldn't read text from that: " + line[4:200])

    def tidy(self) -> None:
        import time
        if self._proc and time.monotonic() - self._used > self.IDLE:
            self.stop()

    def stop(self) -> None:
        with self._lock:
            if self._proc:
                try:
                    self._proc.stdin.close()
                    self._proc.wait(3)
                except Exception:
                    self._proc.kill()
                self._proc = None
            if self._script:
                Path(self._script).unlink(missing_ok=True)
                self._script = None


def ocr(path: Path, pdf: bool = False, pages: int = OCR_PAGES) -> str:
    """The words in a picture (or each page of a PDF), read by Windows on this laptop."""
    if sys.platform != "win32":
        raise DocError("Reading text from pictures needs Windows.")
    with tempfile.NamedTemporaryFile("w", suffix=".ps1", delete=False, encoding="utf-8-sig") as f:
        f.write(OCR_SCRIPT)
        script = f.name
    try:
        done = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", script,
                               "-Path", str(Path(path).resolve()), "-Mode", "pdf" if pdf else "image", "-Pages", str(pages)],
                              capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=300, creationflags=NO_WINDOW)
    finally:
        Path(script).unlink(missing_ok=True)
    if done.returncode:
        raise DocError("Windows couldn't read text from that: " + ((done.stderr or "").strip().splitlines() or ["no details"])[-1][:200])
    return done.stdout.strip()


_READER = None


def _reader():
    """MarkItDown takes about 3 s to load, so it loads the first time a document is read, once."""
    global _READER
    if _READER is None:
        from markitdown import MarkItDown
        _READER = MarkItDown(enable_plugins=False)
    return _READER


def text_of(path: Path) -> dict:
    """{"text", "how"} for a document or picture. Raises DocError for something it can't read."""
    path = Path(path)
    suffix = path.suffix.lower()
    if suffix in PICTURES:
        return {"text": ocr(path)[:MAX_CHARS], "how": "Windows text reader (from the picture)"}
    if suffix not in DOCS:
        raise DocError("That kind of file has no words to read.")
    try:
        text = _reader().convert(str(path)).text_content or ""
    except Exception as e:
        if suffix != ".pdf":
            raise DocError(f"Couldn't read that document: {str(e).splitlines()[0][:200] if str(e) else type(e).__name__}") from None
        text = ""
    if suffix == ".pdf" and len(text.strip()) < 40:  # pages that are only pictures: a scanned PDF
        return {"text": ocr(path, pdf=True)[:MAX_CHARS], "how": f"Windows text reader (scanned PDF, first {OCR_PAGES} pages at most)"}
    return {"text": text[:MAX_CHARS], "how": "MarkItDown", "cut_off": len(text) > MAX_CHARS}
