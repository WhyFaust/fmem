"""Упаковать бинарник и уведомления без моделей и локального состояния."""

import json
from pathlib import Path
import re
import sys
import zipfile

MARKETPLACE = Path(".agents/plugins/marketplace.json")
PLUGIN_FILES = (
    ".codex-plugin/plugin.json",
    "hooks/hooks.json",
    "hooks/memory.ps1",
    "hooks/memory.sh",
    "hooks/runtime-unavailable.json",
    "launchers/fmem.ps1",
    "launchers/fmem.sh",
)


def plugin_source(root):
    marketplace = json.loads((root / MARKETPLACE).read_bytes())
    return root / marketplace["plugins"][0]["source"]["path"]


def zip_marketplace(root):
    marketplace = json.loads((root / MARKETPLACE).read_bytes())
    marketplace["plugins"][0]["source"]["path"] = "./"
    return json.dumps(marketplace, ensure_ascii=False, indent=2) + "\n"


def main():
    target = sys.argv[1]
    if not re.fullmatch(r"[a-z0-9_-]+", target):
        raise ValueError("Некорректная платформа")
    archive = Path(f"fmem-{target}.zip")
    root = Path(__file__).resolve().parents[1]
    plugin = plugin_source(root)
    with zipfile.ZipFile(archive, "w", compression=zipfile.ZIP_DEFLATED) as output:
        for path in sorted(Path("dist").rglob("*")):
            if path.is_file():
                output.write(path, path.relative_to("dist"))
        output.writestr(MARKETPLACE.as_posix(), zip_marketplace(root))
        for name in PLUGIN_FILES:
            output.write(plugin / name, name)
        for path in sorted((root / "docs").rglob("*")):
            if path.is_file():
                output.write(path, path.relative_to(root))
    print(archive)


if __name__ == "__main__":
    main()
