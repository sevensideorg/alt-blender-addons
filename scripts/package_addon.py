"""Build a self-contained Quik Exp add-on ZIP with a platform-specific Go worker."""
import argparse
import os
from pathlib import Path
import subprocess
import zipfile

ROOT = Path(__file__).resolve().parents[1]
TARGETS = ("linux-amd64", "linux-arm64", "windows-amd64", "darwin-amd64", "darwin-arm64")


def package(go, target, output):
    goos, goarch = target.split("-")
    extension = ".exe" if goos == "windows" else ""
    name = "ezy-texture-worker" + extension
    binary = output / "bin" / target / name
    binary.parent.mkdir(parents=True, exist_ok=True)
    environment = dict(os.environ, GOOS=goos, GOARCH=goarch, CGO_ENABLED="0")
    linker_flags = "-s -w -H=windowsgui" if goos == "windows" else "-s -w"
    subprocess.run([go, "build", "-trimpath", "-ldflags=" + linker_flags, "-o", str(binary),
                    "./cmd/ezy-texture-worker"], cwd=ROOT / "workers/texture",
                   env=environment, check=True)
    destination = output / target / "ezy_quik_expoter.zip"
    destination.parent.mkdir(parents=True, exist_ok=True)
    prefix = "_ezy_quik_expoter/"
    with zipfile.ZipFile(destination, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        archive.write(ROOT / "ezy_quik_expoter.py", "ezy_quik_expoter.py")
        archive.write(binary, prefix + f"bin/{target}/{name}")
        archive.write(ROOT / "LICENSE", prefix + "LICENSE")
        archive.write(ROOT / "workers/texture/LICENSE-Go.txt", prefix + "LICENSE-Go.txt")
    print(destination)
    return destination


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--go", default="go", help="Path to the Go compiler (1.24 or later)")
    parser.add_argument("--targets", nargs="+", choices=TARGETS, default=["linux-amd64"])
    parser.add_argument("--output", type=Path, default=ROOT / "dist")
    args = parser.parse_args()
    for target in args.targets:
        package(args.go, target, args.output.resolve())
