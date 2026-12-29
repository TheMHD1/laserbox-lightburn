"""Build an offline Windows x64 application and per-user setup from this checkout.

Build requirements on Windows: the .NET Framework C# compiler, Inno Setup 6,
Python 3.11+ and Pillow. No build tools or separately installed Python at runtime.
"""
from __future__ import annotations

import argparse
import hashlib
import html
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
from urllib.request import urlopen
import zipfile

ROOT = Path(__file__).resolve().parents[1]
APP = "Laserbox for LightBurn"
VERSION = re.search(r'__version__ = "([^"]+)"', (ROOT / "laserbox/__init__.py").read_text("utf-8"))[1]
PYTHON = ("https://www.python.org/ftp/python/3.13.17/python-3.13.17-embed-amd64.zip",
          "9e35319bffedab8b36ad44d8f377cb4f1733bcec257a0b6d04d94f01486ddb38")
PILLOW = ("https://files.pythonhosted.org/packages/d7/ed/1b16fb66a37e1b9e41370b93b2c614c7da761a5b2a41dc333f7af4639962/"
          "pillow-13.0.0-cp313-cp313-win_amd64.whl",
          "9dda0788a9932776a75d8bcc020076edc308ce2508b51f6739a45e3158b3fc42")
ARTIFACTS = ("Laserbox-Setup-x64.exe", "Laserbox-Portable-x64.zip", "Laserbox-Test-Jobs.zip")


def sha(file):
    return hashlib.sha256(file.read_bytes()).hexdigest()


def distribution(cache, ref):
    url, expected = ref
    target = cache / url.rsplit("/", 1)[1]
    if not target.is_file():
        with urlopen(url, timeout=90) as response:
            payload = response.read(32 * 1024 * 1024)
        if hashlib.sha256(payload).hexdigest() != expected:
            raise ValueError(f"Download checksum mismatch for {target.name}")
        target.write_bytes(payload)
    if sha(target) != expected:
        raise ValueError(f"Cache checksum mismatch for {target.name}")
    return target


def icon(path):
    from PIL import Image, ImageDraw
    im = Image.new("RGBA", (512, 512), (0, 0, 0, 0))
    draw = ImageDraw.Draw(im)
    draw.rounded_rectangle((8, 8, 504, 504), 126, fill="#143a37")
    def line(points, color):
        draw.line([(x * 8, y * 8) for x, y in points], fill=color, width=26, joint="curve")
    line([(11, 27), (32, 16), (53, 27), (53, 39), (32, 50), (11, 39), (11, 27), (32, 38), (53, 27)], "#c1f48b")
    line([(32, 38), (32, 50)], "#c1f48b")
    for start, end in [((32, 9), (32, 25)), ((24, 22), (28, 26)), ((40, 22), (36, 26)),
                       ((28, 30), (24, 34)), ((36, 30), (40, 34))]:
        line([start, end], "white")
    im.save(path, sizes=[(n, n) for n in (16, 24, 32, 48, 64, 128, 256)])


def copy_sources(source, dest, extensions):
    for path in sorted(source.rglob("*")):
        if not path.is_file() or path.is_symlink() or path.suffix not in extensions:
            continue
        name = path.relative_to(source)
        if any(x.startswith(".") or x in {"private", "backups", "logs", "__pycache__"} for x in name.parts):
            continue
        out = dest / name
        out.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(path, out)


def stage(bundle, cache):
    runtime = bundle / "runtime"
    packages = runtime / "Lib/site-packages"
    packages.mkdir(parents=True)
    cache.mkdir(exist_ok=True, parents=True)
    with zipfile.ZipFile(distribution(cache, PYTHON)) as archive:
        archive.extractall(runtime)
    with zipfile.ZipFile(distribution(cache, PILLOW)) as archive:
        archive.extractall(packages)
    (runtime / "python313._pth").write_text("python313.zip\n.\nLib\\site-packages\n", "ascii")
    (runtime / "laserbox-bundle.txt").write_text(VERSION + "\n", "ascii")
    copy_sources(ROOT / "laserbox", packages / "laserbox",
                 {".py", ".json", ".html", ".css", ".js", ".svg", ".lbdev", ".clb", ".pdf"})
    copy_sources(ROOT / "examples", bundle / "examples", {".gcode", ".svg", ".md"})
    copy_sources(ROOT / "docs", bundle / "docs", {".md", ".png"})
    shutil.copyfile(ROOT / "windows/laserbox.cmd", bundle / "laserbox.cmd")
    for doc in ("README.md", "SAFETY.md", "LICENSE", "CHANGELOG.md"):
        shutil.copyfile(ROOT / doc, bundle / ("LICENSE.txt" if doc == "LICENSE" else doc))
    for doc, target in [("docs/WINDOWS.md", "Start Here.html"), ("SAFETY.md", "Safety.html"),
                        ("examples/README.md", "Test guide.html")]:
        document = html.escape((ROOT / doc).read_text("utf-8"))
        document = re.sub(r'(?m)^# (.+)$', r'<h1>\1</h1>', document)
        document = re.sub(r'(?m)^## (.+)$', r'<h2>\1</h2>', document)
        document = re.sub(r'\*\*(.+?)\*\*', r'<strong>\1</strong>', document)
        document = re.sub(r'`([^`\n]+)`', r'<code>\1</code>', document)
        document = re.sub(r'\[([^\]]+)\]\(([^)]+)\)', r'\1', document)
        template = (ROOT / "windows/guide.html").read_text("utf-8")
        (bundle / target).write_text(template.replace("{{CONTENT}}", document), "utf-8")
    (bundle / "Third-party notices.txt").write_text(
        "CPython 3.13.17 for Windows x64 (Python Software Foundation)\n"
        "See runtime/LICENSE.txt and https://www.python.org/downloads/release/python-31317/\n\n"
        "Pillow 13.0.0 and its bundled image libraries\n"
        "See runtime/Lib/site-packages/pillow-13.0.0.dist-info/licenses/LICENSE\n"
        "https://pypi.org/project/pillow/13.0.0/\n", "utf-8")


def compile_app(bundle, release, work):
    compiler = Path(os.environ["WINDIR"]) / "Microsoft.NET/Framework64/v4.0.30319/csc.exe"
    setup = shutil.which("iscc") or Path(os.environ["ProgramFiles(x86)"]) / "Inno Setup 6/ISCC.exe"
    ico = work / "Laserbox.ico"
    icon(ico)
    subprocess.run([str(compiler), "/nologo", "/target:winexe", "/platform:x64", "/optimize+",
                    "/codepage:65001", "/r:System.Windows.Forms.dll", "/r:System.Drawing.dll",
                    "/r:System.Web.Extensions.dll", "/win32icon:" + str(ico),
                    "/out:" + str(bundle / (APP + ".exe")), str(ROOT / "windows/Launcher.cs")], check=True)
    subprocess.run([str(setup), "/Qp", "/DProductVersion=" + VERSION, "/DSourceDirPath=" + str(bundle),
                    "/DReleaseDir=" + str(release), "/DIconFile=" + str(ico),
                    str(ROOT / "windows/Installer.iss")], check=True)


def archive(source, target):
    with zipfile.ZipFile(target, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=7) as z:
        for path in sorted(source.rglob("*")):
            if path.is_file() and not path.is_symlink():
                z.write(path, path.relative_to(source.parent).as_posix())


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cache", type=Path, default=ROOT / "build/windows-cache")
    parser.add_argument("--output", type=Path, default=ROOT / "dist/windows")
    args = parser.parse_args()
    out = args.output.resolve()
    out.mkdir(parents=True, exist_ok=True)
    if os.name != "nt":
        parser.error("The .NET launcher and Inno Setup require a Windows x64 build machine.")
    with tempfile.TemporaryDirectory(prefix="Laserbox build ") as temp:
        work = Path(temp)
        bundle = work / APP
        stage(bundle, args.cache)
        compile_app(bundle, out, work)
        archive(bundle, out / ARTIFACTS[1])
        archive(bundle / "examples", out / ARTIFACTS[2])
    lines = [sha(out / name) + "  " + name for name in ARTIFACTS]
    (out / "SHA256SUMS.txt").write_bytes(("\n".join(lines)+"\n").encode("ascii"))
    print("\n".join(lines))


if __name__ == "__main__":
    main()
