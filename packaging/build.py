"""Build the ready-to-share OrgScrapper package for the current system.

    pip install -r requirements.txt pyinstaller
    python packaging/build.py

Produces dist/OrgScrapper-<windows|macos|linux>.zip containing the single-file executable, a
bilingual quick-start guide, the sample directory, the licence and the optional SearXNG files.
The same script runs in the GitHub release workflow.
"""
from __future__ import annotations

import os
import platform
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import zipfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PACKAGING = os.path.join(ROOT, "packaging")
DIST = os.path.join(ROOT, "dist")


def app_version() -> str:
    with open(os.path.join(ROOT, "app.py"), encoding="utf-8") as fh:
        match = re.search(r'^VERSION = "([^"]+)"', fh.read(), re.M)
    return match.group(1) if match else "0.0.0"


def system_name() -> str:
    return {"Windows": "windows", "Darwin": "macos"}.get(platform.system(), "linux")


def build_executable(windows: bool, work: str) -> str:
    """PyInstaller works in a temporary folder: its logs hold local paths that must not stay in the project."""
    cmd = [
        sys.executable, "-m", "PyInstaller", "--onefile", "--noconfirm", "--clean", "--name", "OrgScrapper",
        "--distpath", os.path.join(work, "exe"), "--workpath", os.path.join(work, "work"), "--specpath", work,
        "--add-data", f"{os.path.join(ROOT, 'static')}{os.pathsep}static",
        "--collect-submodules", "uvicorn", "--collect-submodules", "ddgs", "--collect-all", "primp",
    ]
    if windows:
        cmd += ["--icon", os.path.join(PACKAGING, "orgscrapper.ico")]
    cmd.append(os.path.join(ROOT, "app.py"))
    print("Running PyInstaller ...", flush=True)
    subprocess.run(cmd, check=True, cwd=ROOT)
    return os.path.join(work, "exe", "OrgScrapper.exe" if windows else "OrgScrapper")


def main() -> None:
    windows = platform.system() == "Windows"
    version = app_version()
    name = f"OrgScrapper-{system_name()}"
    work = tempfile.mkdtemp(prefix="orgscrapper-build-")
    try:
        package(windows, version, name, build_executable(windows, work))
    finally:
        shutil.rmtree(work, ignore_errors=True)


def package(windows: bool, version: str, name: str, exe: str) -> None:
    stage = os.path.join(DIST, name)
    shutil.rmtree(stage, ignore_errors=True)
    os.makedirs(os.path.join(stage, "searxng"))
    shutil.copy2(exe, stage)
    with open(os.path.join(PACKAGING, "QUICKSTART.txt"), encoding="utf-8") as fh:
        guide = fh.read().replace("{version}", version)
    newline = "\r\n" if windows else "\n"
    with open(os.path.join(stage, "LISEZMOI - README.txt"), "w", encoding="utf-8-sig" if windows else "utf-8",
              newline=newline) as fh:
        fh.write(guide)
    shutil.copy2(os.path.join(ROOT, "sample_team.csv"), os.path.join(stage, "exemple_annuaire.csv"))
    shutil.copy2(os.path.join(ROOT, "LICENSE"), os.path.join(stage, "LICENSE.txt"))
    for item in ("settings.yml", "start-searxng.bat" if windows else "start-searxng.sh"):
        shutil.copy2(os.path.join(ROOT, "searxng", item), os.path.join(stage, "searxng", item))

    archive = os.path.join(DIST, f"{name}.zip")
    if os.path.exists(archive):
        os.remove(archive)
    with zipfile.ZipFile(archive, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as zf:
        for folder, _, files in os.walk(stage):
            for file in sorted(files):
                path = os.path.join(folder, file)
                arc = os.path.join(name, os.path.relpath(path, stage)).replace(os.sep, "/")
                info = zipfile.ZipInfo.from_file(path, arc)
                info.compress_type = zipfile.ZIP_DEFLATED
                executable = file in ("OrgScrapper", "start-searxng.sh")
                mode = 0o755 if executable else 0o644
                info.external_attr = (stat.S_IFREG | mode) << 16
                with open(path, "rb") as fh:
                    zf.writestr(info, fh.read())
    size = os.path.getsize(archive) / 1e6
    print(f"\nOrgScrapper {version}: {archive} ({size:.0f} MB)")


if __name__ == "__main__":
    main()
