"""Build a Python 3.12 x86_64 Lambda archive from pinned serving wheels."""

import hashlib
import shutil
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import ZIP_DEFLATED, ZipFile

SOURCE = Path(__file__).resolve().parent
PROJECT = SOURCE.parents[1]
OUTPUT = PROJECT.parent / ".final-build" / "serverless"
ARCHIVE = OUTPUT / "radar-lambda.zip"


def main():
    OUTPUT.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=OUTPUT) as temporary:
        workspace = Path(temporary)
        package = workspace / "package"
        subprocess.run(
            [
                "uv", "pip", "install", "--target", str(package),
                "--python-version", "3.12",
                "--python-platform", "x86_64-manylinux_2_28",
                "--only-binary", ":all:",
                "--requirements", str(SOURCE / "requirements.txt"),
            ],
            check=True,
        )
        shutil.copyfile(SOURCE / "radar_lambda.py", package / "radar_lambda.py")
        radar = package / "radar"
        radar.mkdir()
        for name in ("__init__.py", "web.py"):
            shutil.copyfile(PROJECT / "radar" / name, radar / name)
        shutil.copytree(PROJECT / "radar" / "static", radar / "static")

        if not list(package.glob("pydantic_core/*cpython-312-x86_64-linux-gnu.so")):
            raise RuntimeError("The package is missing the Linux x86_64 Python 3.12 extension.")
        candidate = workspace / ARCHIVE.name
        with ZipFile(candidate, "w", ZIP_DEFLATED) as archive:
            for path in sorted(package.rglob("*")):
                relative = path.relative_to(package)
                if path.is_file() and "__pycache__" not in relative.parts and relative.parts[0] != "bin":
                    archive.write(path, relative.as_posix())
        with ZipFile(candidate) as archive:
            damaged = archive.testzip()
            if damaged:
                raise RuntimeError(f"Damaged archive entry: {damaged}")
            unpacked_size = sum(info.file_size for info in archive.infolist())
        if candidate.stat().st_size >= 50 * 1024**2 or unpacked_size >= 250 * 1024**2:
            raise RuntimeError("Archive is too large for direct Lambda upload.")
        candidate.replace(ARCHIVE)
    digest = hashlib.sha256(ARCHIVE.read_bytes()).hexdigest()
    print(f"{ARCHIVE} ({ARCHIVE.stat().st_size:,} bytes compressed, {unpacked_size:,} bytes unpacked)")
    print(f"SHA-256 {digest}")


if __name__ == "__main__":
    main()
