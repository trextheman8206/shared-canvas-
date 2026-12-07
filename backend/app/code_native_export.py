"""Package a self-contained HTML export without running its scripts at build time."""
from __future__ import annotations

import hashlib
import os
import re
import secrets
import shutil
import subprocess
import tempfile
import zipfile
from pathlib import Path
from xml.sax.saxutils import quoteattr

MAX_HTML_BYTES = 12_000_000


class NativeExportError(RuntimeError):
    """User-facing export setup or build failure."""


def _run(tool: Path, *args: object, cwd: Path, step: str) -> None:
    try:
        result = subprocess.run(
            [str(tool), *map(str, args)], cwd=cwd, shell=False, capture_output=True,
            timeout=60, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise NativeExportError(f"{step} could not run or timed out.") from exc
    if result.returncode:
        # Tool output can disclose local directories or signing arguments. Keep user errors short.
        raise NativeExportError(f"{step} failed (exit {result.returncode}).")


def _java_tool(name: str) -> Path:
    suffix = ".exe" if os.name == "nt" else ""
    java = os.environ.get("JAVA_HOME")
    if java:
        candidate = Path(java) / "bin" / (name + suffix)
        if candidate.is_file():
            return candidate
    executable = shutil.which(name)
    if executable:
        return Path(executable)
    raise NativeExportError("Android export needs a JDK with java, javac, and keytool.")


_CS = r'''
using System;
using System.Diagnostics;
using System.IO;
using System.Reflection;
using System.Windows.Forms;
static class ExportedPage {
    [STAThread] static void Main() {
        try {
            string dir = Path.Combine(Path.GetTempPath(), "SharedCanvasExports", Guid.NewGuid().ToString("N"));
            Directory.CreateDirectory(dir);
            string path = Path.Combine(dir, "index.html");
            using (var source = Assembly.GetExecutingAssembly().GetManifestResourceStream("app.html"))
            using (var target = File.Create(path)) { source.CopyTo(target); }
            Process.Start(new ProcessStartInfo(path) { UseShellExecute = true });
        } catch {
            MessageBox.Show("Could not open the exported page in your default browser.", "Shared Canvas Export");
        }
    }
}
'''


def _windows(html: bytes, work: Path) -> bytes:
    if os.name != "nt":
        raise NativeExportError("Windows EXE export needs a Windows host with the .NET Framework C# compiler.")
    win = Path(os.environ.get("SystemRoot", r"C:\Windows"))
    compilers = [win / "Microsoft.NET" / arch / "v4.0.30319" / "csc.exe" for arch in ("Framework64", "Framework")]
    compiler = next((p for p in compilers if p.is_file()), None)
    if compiler is None:
        raise NativeExportError("The Windows .NET Framework C# compiler was not found.")
    (work / "app.html").write_bytes(html)
    (work / "ExportedPage.cs").write_text(_CS, encoding="utf-8")
    _run(compiler, "/nologo", "/target:winexe", "/out:export.exe", "/resource:app.html,app.html",
         "/reference:System.Windows.Forms.dll", "ExportedPage.cs", cwd=work, step="Windows compilation")
    return (work / "export.exe").read_bytes()


_ACTIVITY = r'''
package canvas.exported;
import android.app.Activity;
import android.os.Bundle;
import android.webkit.WebView;
import android.webkit.WebSettings;
import android.webkit.WebViewClient;
import android.webkit.WebResourceRequest;
import java.io.InputStream;
import java.nio.charset.StandardCharsets;
import java.io.ByteArrayOutputStream;

public final class MainActivity extends Activity {
    @Override public void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);
        WebView view = new WebView(this);
        WebSettings settings = view.getSettings();
        settings.setJavaScriptEnabled(true);
        settings.setDomStorageEnabled(true);
        settings.setAllowFileAccess(false);
        settings.setAllowContentAccess(false);
        settings.setBlockNetworkLoads(true);
        view.setWebViewClient(new WebViewClient() {
            @Override public boolean shouldOverrideUrlLoading(WebView v, WebResourceRequest r) {
                return !r.getUrl().toString().startsWith("https://canvas-export.invalid/");
            }
        });
        setContentView(view);
        try (InputStream source = getAssets().open("index.html")) {
            ByteArrayOutputStream data = new ByteArrayOutputStream();
            byte[] buffer = new byte[8192];
            int count;
            while ((count = source.read(buffer)) != -1) data.write(buffer, 0, count);
            view.loadDataWithBaseURL("https://canvas-export.invalid/", new String(data.toByteArray(), StandardCharsets.UTF_8),
                                     "text/html", "UTF-8", null);
        } catch (Exception error) {
            view.loadData("The exported page could not be opened.", "text/plain", "UTF-8");
        }
    }
}
'''


def _sdk_parts() -> tuple[Path, Path]:
    names = [os.environ.get("ANDROID_SDK_ROOT"), os.environ.get("ANDROID_HOME")]
    if os.environ.get("LOCALAPPDATA"):
        names.append(str(Path(os.environ["LOCALAPPDATA"]) / "Android" / "Sdk"))
    names.append(str(Path.home() / "Android" / "Sdk"))
    roots = [Path(p) for p in names if p]
    for root in roots:
        platforms = [(int(p.parent.name[8:]), p) for p in root.glob("platforms/android-*/android.jar")
                     if p.parent.name[8:].isdigit()]
        tools = [p for p in root.glob("build-tools/*") if p.is_dir() and re.fullmatch(r"\d+(?:\.\d+)+", p.name)]
        suffix = ".exe" if os.name == "nt" else ""
        tools = [p for p in tools if all((p / n).is_file() for n in
                 ("aapt2" + suffix, "zipalign" + suffix, "lib/d8.jar", "lib/apksigner.jar"))]
        if platforms and tools:
            return max(platforms)[1], max(tools, key=lambda p: tuple(map(int, p.name.split("."))))
    raise NativeExportError("Android export needs an installed Android SDK platform and Android SDK Build-Tools.")


def _android(html: bytes, title: str, work: Path) -> bytes:
    platform, tools = _sdk_parts()
    java, javac, keytool = (_java_tool(n) for n in ("java", "javac", "keytool"))
    suffix = ".exe" if os.name == "nt" else ""
    digest = hashlib.sha256(html + secrets.token_bytes(16)).hexdigest()[:20]
    package = f"canvas.exported.app.a{digest}"
    label = quoteattr("".join(c for c in title.strip() if c.isalnum() or c in " -_")[:70] or "Shared Canvas Export")
    (work / "AndroidManifest.xml").write_text(f'''<manifest xmlns:android="http://schemas.android.com/apk/res/android"
        package="{package}" android:versionCode="1" android:versionName="1.0">
      <uses-sdk android:minSdkVersion="24" android:targetSdkVersion="35" />
      <application android:label={label} android:allowBackup="false" android:usesCleartextTraffic="false">
        <activity android:name="canvas.exported.MainActivity" android:exported="true">
          <intent-filter><action android:name="android.intent.action.MAIN" />
          <category android:name="android.intent.category.LAUNCHER" /></intent-filter>
        </activity>
      </application></manifest>''', encoding="utf-8")
    for sub in ("assets", "classes", "dex"):
        (work / sub).mkdir()
    (work / "assets/index.html").write_bytes(html)
    (work / "MainActivity.java").write_text(_ACTIVITY, encoding="utf-8")
    _run(javac, "--release", 8, "-encoding", "UTF-8", "-classpath", platform, "-d", "classes", "MainActivity.java",
         cwd=work, step="Android compilation")
    _run(java, "-cp", tools / "lib/d8.jar", "com.android.tools.r8.D8", "--lib", platform, "--min-api", 24,
         "--output", "dex", *sorted((work / "classes").rglob("*.class")), cwd=work, step="Android bytecode conversion")
    _run(tools / ("aapt2" + suffix), "link", "-I", platform, "--manifest", "AndroidManifest.xml",
         "-A", "assets", "-o", "unsigned.apk", cwd=work, step="Android resource packaging")
    with zipfile.ZipFile(work / "unsigned.apk", "a", compression=zipfile.ZIP_DEFLATED) as apk:
        apk.write(work / "dex/classes.dex", "classes.dex")
    _run(tools / ("zipalign" + suffix), "-f", 4, "unsigned.apk", "aligned.apk", cwd=work, step="Android alignment")
    secret = secrets.token_hex(16)
    _run(keytool, "-genkeypair", "-keystore", "debug.p12", "-storetype", "PKCS12", "-storepass", secret,
         "-alias", "export", "-keyalg", "RSA", "-keysize", 2048, "-validity", 3650,
         "-dname", "CN=Shared Canvas Local Export", cwd=work, step="Android debug key creation")
    signer = tools / "lib/apksigner.jar"
    _run(java, "-jar", signer, "sign", "--ks", "debug.p12", "--ks-key-alias", "export",
         "--ks-pass", "pass:" + secret, "--out", "export.apk", "aligned.apk", cwd=work, step="Android APK signing")
    _run(java, "-jar", signer, "verify", "export.apk", cwd=work, step="Android APK signature verification")
    return (work / "export.apk").read_bytes()


def build_native(html: str, title: str, target: str) -> bytes:
    """Build in a temporary directory; never execute or compile the user's HTML as host code."""
    if target not in ("exe", "apk"):
        raise NativeExportError("Expected EXE or APK.")
    payload = html.encode("utf-8")
    if not payload.strip() or len(payload) > MAX_HTML_BYTES:
        raise NativeExportError("The HTML bundle must be nonempty and smaller than 12 MB.")
    with tempfile.TemporaryDirectory(prefix="shared-canvas-export-") as directory:
        work = Path(directory)
        return _windows(payload, work) if target == "exe" else _android(payload, title, work)

