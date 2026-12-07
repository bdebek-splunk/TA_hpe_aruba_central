"""Post-build hooks called by `ucc-gen build` (runs after the libraries are installed)."""

import base64
import csv
import hashlib
import os
import shutil
import subprocess
from pathlib import Path

BINARY_SUFFIXES = (".so", ".dylib", ".pyd", ".dll", ".exe")
REMOVE_PATHS = ("local", "lib/bin", "metadata/local.meta")
SOURCE_ROOT = os.path.dirname(os.path.abspath(__file__))


def _install_documentation(ta_root: str) -> None:
    """UCC regenerates the nav and does not know about the documentation view."""
    src = os.path.join(SOURCE_ROOT, "package", "default", "data", "ui", "views", "documentation.xml")
    dst_dir = os.path.join(ta_root, "default", "data", "ui", "views")
    os.makedirs(dst_dir, exist_ok=True)
    shutil.copy(src, os.path.join(dst_dir, "documentation.xml"))

    nav_path = os.path.join(ta_root, "default", "data", "ui", "nav", "default.xml")
    with open(nav_path, encoding="utf-8") as handle:
        nav = handle.read()
    if 'name="documentation"' in nav:
        return
    needle = '<view name="configuration" default="true"/>'
    if needle not in nav:
        raise RuntimeError("UCC nav has no configuration entry to attach Documentation to")
    nav = nav.replace(needle, needle + '\n    <view name="documentation"/>', 1)
    with open(nav_path, "w", encoding="utf-8") as handle:
        handle.write(nav)


def _patch_urllib3(ta_root: str) -> None:
    """Backport response limits while splunktaucclib still requires urllib3 1.x."""
    lib = Path(ta_root) / "lib"
    record = lib / "urllib3-1.26.20.dist-info" / "RECORD"
    response_path = "urllib3/response.py"
    response = lib / response_path
    if not (record.is_file() and response.is_file()):
        raise RuntimeError("Expected urllib3 1.26.20 in the build. Review the response backports.")

    original_sha = "50f80b9a71e3e33ef56671fc8af60eca77004e27d33b0f4542e914a839dc9027"
    patched_sha = "dee17b068a8a65190734b0b07ddac2a90a0b7f079fbf742c20a5155d5f7ee760"
    current_sha = hashlib.sha256(response.read_bytes()).hexdigest()
    with record.open(encoding="utf-8", newline="") as handle:
        rows = list(csv.reader(handle))
    matches = [row for row in rows if row and row[0] == response_path]
    if len(matches) != 1:
        raise RuntimeError("Expected one urllib3/response.py entry in the wheel RECORD.")

    if current_sha == original_sha:
        patch = Path(SOURCE_ROOT) / "patches" / "urllib3-1.26.20-response-limits.patch"
        subprocess.run(
            ["patch", "-s", "-f", "-F", "0", "-p1", "-V", "never", "-i", str(patch)],
            cwd=lib,
            check=True,
        )
    payload = response.read_bytes()
    digest = hashlib.sha256(payload)
    if digest.hexdigest() != patched_sha:
        raise RuntimeError("Unexpected urllib3 response.py checksum. Review the response backports.")

    encoded = base64.urlsafe_b64encode(digest.digest()).decode("ascii").rstrip("=")
    matches[0][:] = [response_path, "sha256=" + encoded, str(len(payload))]
    with record.open("w", encoding="utf-8", newline="") as handle:
        csv.writer(handle).writerows(rows)


def cleanup_output_files(output_path: str, ta_name: str) -> None:
    ta_root = os.path.join(output_path, ta_name)

    for rel in REMOVE_PATHS:
        path = os.path.join(ta_root, rel)
        if os.path.isdir(path):
            shutil.rmtree(path)
        elif os.path.exists(path):
            os.remove(path)

    _patch_urllib3(ta_root)
    _install_documentation(ta_root)
    license_src = os.path.join(SOURCE_ROOT, "LICENSE")
    if os.path.isfile(license_src):
        shutil.copy(license_src, os.path.join(ta_root, "LICENSE"))
    # App icons stay in static/. The documentation image must be web-accessible.
    logo_name = "libidibia_coriaria.png"
    logo_src = os.path.join(ta_root, "static", logo_name)
    logo_dir = os.path.join(ta_root, "appserver", "static")
    os.makedirs(logo_dir, exist_ok=True)
    shutil.move(logo_src, os.path.join(logo_dir, logo_name))

    binaries = []
    for root, dirs, files in os.walk(ta_root):
        if "__pycache__" in dirs:
            shutil.rmtree(os.path.join(root, "__pycache__"))
            dirs.remove("__pycache__")
        for name in files:
            if name.endswith(BINARY_SUFFIXES):
                binaries.append(os.path.relpath(os.path.join(root, name), ta_root))
    if binaries:
        raise RuntimeError(
            "Platform-specific binaries found in the add-on; exclude them in package/lib/exclude.txt "
            "or build the library without binaries: " + ", ".join(sorted(binaries))
        )
