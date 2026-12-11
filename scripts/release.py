"""Проверка версии и публикация уже собранного выпуска fmem."""

import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tomllib
from zipfile import ZipFile

from package import plugin_source

TARGETS = (
    "x86_64-unknown-linux-gnu",
    "x86_64-pc-windows-msvc",
    "x86_64-apple-darwin",
    "aarch64-apple-darwin",
)
VERSION = r"(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)"


def checked_version(root):
    package = tomllib.loads((root / "Cargo.toml").read_text(encoding="utf-8"))["package"]
    plugin = json.loads((plugin_source(root) / ".codex-plugin/plugin.json").read_text(encoding="utf-8"))
    locked = tomllib.loads((root / "Cargo.lock").read_text(encoding="utf-8"))["package"]
    version = package["version"]
    if not re.fullmatch(VERSION, version) or plugin["version"] != version or [
        item["version"] for item in locked if item["name"] == "fmem" and "source" not in item
    ] != [version]:
        raise ValueError("Версии Cargo.toml, Cargo.lock и плагина должны совпадать")
    return version


def gh(*args):
    return subprocess.check_output(["gh", *args], text=True, encoding="utf-8").strip()


def checksum(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def verify_archive(path, binary, version):
    with ZipFile(path) as archive:
        manifest = json.loads(archive.read(".codex-plugin/plugin.json"))
        with archive.open(binary.name) as packed:
            if manifest["version"] != version or (
                hashlib.file_digest(packed, "sha256").hexdigest() != checksum(binary)
            ):
                raise ValueError(f"{path}: версия плагина или бинарник в ZIP не совпадает со сборкой")


def release_files(dist):
    archives = [dist / f"fmem-{target}.zip" for target in TARGETS]
    if set(dist.glob("*.zip")) != set(archives) or any(
        not path.is_file() or path.stat().st_size == 0 for path in archives
    ):
        raise ValueError("Ожидались четыре непустых архива fmem")
    sums = dist / "SHA256SUMS"
    sums.write_text("".join(f"{checksum(path)}  {path.name}\n" for path in archives),
                    encoding="ascii", newline="\n")
    return [*archives, sums]


def release_list(run, api):
    return [release for page in json.loads(run("api", "--paginate", "--slurp", f"{api}/releases"))
            for release in page]


def publish(version, dist, env, run=gh):
    repo, sha = env["GH_REPO"], env["GITHUB_SHA"]
    if (env["GITHUB_EVENT_NAME"], env["GITHUB_REF"], repo) != (
        "push", "refs/heads/main", "WhyFaust/fmem"
    ) or not re.fullmatch(r"[a-f0-9]{40}", sha):
        raise ValueError("Релиз возможен только для проверенного push в WhyFaust/fmem:main")
    tag = f"v{version}"
    api = f"repos/{repo}"
    releases = release_list(run, api)
    current = next((release for release in releases if release["tag_name"] == tag), None)
    if current and not current["draft"]:
        print(f"{tag}: уже опубликован, изменений нет")
        return
    newer = [entry["tag_name"][1:] for entry in releases if not entry["draft"]
             and re.fullmatch("v" + VERSION, entry["tag_name"])]
    if any(tuple(map(int, item.split("."))) > tuple(map(int, version.split("."))) for item in newer):
        raise ValueError(f"{tag}: версия ниже уже опубликованной")
    if current and current["target_commitish"] != sha:
        raise ValueError(f"{tag}: черновик выпуска закреплён за другим коммитом")
    if not current and run("api", f"{api}/git/ref/heads/main", "--jq", ".object.sha") != sha:
        print(f"{tag}: main обновился; выпуск выполнит актуальная сборка")
        return
    refs = json.loads(run("api", f"{api}/git/matching-refs/tags/{tag}"))
    if any(ref["ref"] == f"refs/tags/{tag}" for ref in refs):
        if not current or run("api", f"{api}/commits/{tag}", "--jq", ".sha") != sha:
            raise ValueError(f"{tag}: существующий тег нельзя использовать для этого выпуска")
    files = release_files(dist)
    if not current:
        run("release", "create", tag, "--draft", "--target", sha, "--generate-notes")
    run("release", "upload", tag, *map(str, files), "--clobber")
    draft = next((release for release in release_list(run, api) if release["tag_name"] == tag), None)
    if not draft or not draft["draft"] or draft["target_commitish"] != sha:
        raise ValueError(f"{tag}: черновик выпуска изменился перед публикацией")
    assets = draft["assets"]
    expected = {path.name: ("uploaded", path.stat().st_size, f"sha256:{checksum(path)}") for path in files}
    actual = {asset["name"]: (asset["state"], asset["size"], asset["digest"]) for asset in assets}
    if actual != expected:
        raise ValueError(f"{tag}: загруженные файлы не совпадают с проверенной сборкой")
    print(run("release", "edit", tag, "--draft=false", "--latest"))
    if run("api", f"{api}/commits/{tag}", "--jq", ".sha") != sha:
        raise ValueError(f"{tag}: GitHub не подтвердил SHA опубликованного тега")


if __name__ == "__main__":
    version = checked_version(Path.cwd())
    if sys.argv[1:] == ["version"]:
        print(version)
    elif len(sys.argv) == 4 and sys.argv[1] == "verify":
        verify_archive(Path(sys.argv[2]), Path(sys.argv[3]), version)
    elif len(sys.argv) == 3 and sys.argv[1] == "publish":
        publish(version, Path(sys.argv[2]), os.environ)
    else:
        sys.exit("Использование: release.py version | verify ARCHIVE BINARY | publish DIR")
