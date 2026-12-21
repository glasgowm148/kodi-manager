"""Build a deterministic Kodi companion ZIP from the canonical Python/web sources."""
import argparse
import hashlib
import re
import tempfile
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

ROOT = Path(__file__).resolve().parents[1]
ADDON_ID = "service.kodi.addonadmin"


def build(destination=None):
    addon = ROOT / "addon" / ADDON_ID
    metadata = (addon / "addon.xml").read_text(encoding="utf-8")
    version = re.search(r'<addon[^>]+version="([^"]+)"', metadata).group(1)
    namespace = {}
    exec((ROOT / "src/kodi_manager/version.py").read_text(), namespace)
    if version != namespace["VERSION"]:
        raise ValueError("Library and Kodi companion versions differ")
    out = Path(destination or ROOT / "dist")
    out.mkdir(parents=True, exist_ok=True)
    target = out / (ADDON_ID + "-" + version + ".zip")
    entries = {
        "addon.xml": addon / "addon.xml", "LICENSE": ROOT / "LICENSE",
        "resources/settings.xml": addon / "settings.xml",
    }
    for source, prefix, extensions in (
        (ROOT / "src/kodi_manager", "resources/lib", {".py", ".sh"}),
        (ROOT / "web", "resources/web", {".js", ".css", ".html"}),
        (addon / "language", "resources/language", {".po"}),
        (addon / "resources", "resources", {".png", ".jpg"}),
    ):
        for path in source.rglob("*"):
            if path.is_file() and path.suffix in extensions and "__pycache__" not in path.parts:
                entries[prefix + "/" + path.relative_to(source).as_posix()] = path
    for asset in re.findall(r"<(?:icon|fanart|banner|clearlogo|screenshot)>([^<]+)</", metadata):
        if asset not in entries:
            raise ValueError("addon.xml names a missing asset: " + asset)
    # Stage both files beside the destination. A failed read or ZIP write must
    # leave the previous complete package and checksum available.
    with tempfile.TemporaryDirectory(dir=out) as tmp:
        staged = Path(tmp) / target.name
        with ZipFile(staged, "w", ZIP_DEFLATED) as archive:
            for relative, source in sorted(entries.items()):
                if source.is_symlink():
                    raise ValueError("Linked package source: " + relative)
                info = ZipInfo(ADDON_ID + "/" + relative, (2026, 1, 1, 0, 0, 0))
                info.compress_type = ZIP_DEFLATED
                info.external_attr = 0o100644 << 16
                archive.writestr(info, source.read_bytes())
        checksum = hashlib.sha256(staged.read_bytes()).hexdigest()
        sidecar = staged.with_suffix(".zip.sha256")
        sidecar.write_text(checksum + "  " + target.name + "\n")
        staged.replace(target)
        sidecar.replace(target.with_suffix(".zip.sha256"))
    return target


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path)
    print(build(parser.parse_args().output))
