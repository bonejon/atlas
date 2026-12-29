# PyInstaller spec: a standalone Atlas.app (Python and every package bundled).
# Build with:  packaging/build_app.sh   (see that script for details)
import sys
from pathlib import Path
from PyInstaller.utils.hooks import collect_all

REPO = Path(SPECPATH).resolve().parent
VERSION = "0.1.0"
sys.path.insert(0, str(REPO))

datas = [(str(REPO / "gui.html"), "."), (str(REPO / "static"), "static")]
for f in ("atlas_mark.svg", "atlas_icon.png", "atlas_touch_180.png", "atlas_192.png",
          "atlas_512.png", "atlas_sw.js"):
    datas.append((str(REPO / f), "."))
binaries, hidden = [], []
for pkg in ("webview", "faster_whisper", "ctranslate2", "sherpa_onnx", "onnxruntime",
            "sounddevice", "uvicorn", "pyttsx3", "qrcode", "pywebpush", "tokenizers"):
    d, b, h = collect_all(pkg)
    datas += d
    binaries += b
    hidden += h
hidden += [m.stem for m in REPO.glob("atlas*.py")] + [
    "uvicorn.lifespan.on", "uvicorn.protocols.http.h11_impl", "uvicorn.protocols.http.httptools_impl",
    "uvicorn.protocols.websockets.websockets_impl", "uvicorn.protocols.websockets.wsproto_impl",
    "uvicorn.loops.asyncio", "uvicorn.loops.uvloop", "websockets.legacy.server",
    "objc", "Foundation", "AppKit", "WebKit", "UserNotifications"]

a = Analysis([str(Path(SPECPATH) / "entry.py")], pathex=[str(REPO)], binaries=binaries, datas=datas,
             hiddenimports=hidden, excludes=["tkinter", "matplotlib", "IPython", "pytest"],
             noarchive=False)
pyz = PYZ(a.pure)
exe = EXE(pyz, a.scripts, [], exclude_binaries=True, name="Atlas", console=False,
          argv_emulation=False, target_arch=None)  # the build Python is arm64 already
coll = COLLECT(exe, a.binaries, a.datas, name="Atlas")
app = BUNDLE(coll, name="Atlas.app", icon=str(Path(SPECPATH) / "atlas.icns"),
             bundle_identifier="local.assistant.atlas", version=VERSION,
             info_plist={
                 "CFBundleName": "Atlas", "CFBundleDisplayName": "Atlas",
                 "CFBundleShortVersionString": VERSION, "CFBundleVersion": VERSION,
                 "LSMinimumSystemVersion": "12.0", "NSHighResolutionCapable": True,
                 "NSMicrophoneUsageDescription": "Atlas listens when you talk to it. Speech is processed on this Mac.",
                 "NSDesktopFolderUsageDescription": "Atlas can work with files in folders you share with it.",
                 "NSDocumentsFolderUsageDescription": "Atlas can work with files in folders you share with it.",
                 "NSDownloadsFolderUsageDescription": "Atlas can work with files in folders you share with it.",
             })
