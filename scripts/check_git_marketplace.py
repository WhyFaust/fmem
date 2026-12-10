"""Проверить нативную Git-установку fmem без обращений к моделям."""
from argparse import ArgumentParser
import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import tempfile
import time
from zipfile import ZipFile

from check_codex_hooks import (
    AppServer, call, configure, fixture_environment, list_hooks, require, staged_candidate,
)

UPSTREAM = "https://github.com/WhyFaust/fmem.git"
RELEASE = "https://github.com/WhyFaust/fmem/releases/download/v"


def check(codex, archive, root, source_ref=None):
    workspace, profile, state, vault, mirror = (root / part for part in (
        "project", "profile", "state", "test vault", "git mirror",
    ))
    workspace.mkdir()
    (vault / ".obsidian").mkdir(parents=True)
    env = fixture_environment(root, profile, state)
    configure(profile, env, workspace, state, 1)
    if source_ref is None:
        source = Path(__file__).resolve().parents[1]
        mirror.mkdir()
        for name in (".codex-plugin", ".agents", "hooks", "launchers"):
            shutil.copytree(source / name, mirror / name)
        for args in (
            ["init", "--quiet", "-b", "main"],
            ["add", "."],
            ["-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid",
             "commit", "--quiet", "-m", "Exact source package"],
        ):
            subprocess.run(["git", *args], cwd=mirror, env=env, check=True, timeout=15)
        with (Path(env["HOME"]) / ".gitconfig").open("a", encoding="utf-8") as file:
            file.write(f'[url "{mirror.as_uri()}"]\n    insteadOf = {UPSTREAM}\n')
    call(codex, ["plugin", "marketplace", "add", UPSTREAM, "--ref", source_ref or "main", "--json"], workspace, env)
    install = call(codex, ["plugin", "add", "fmem@fmem", "--json"], workspace, env)
    package = Path(install["installedPath"])
    require((package / "launchers/fmem.sh").is_file() and not (package / "fmem").exists(),
            "Установленная Git-копия должна содержать launcher, но не бинарник")
    with AppServer(codex, workspace, env, root / "discovery.log") as server:
        deadline = time.monotonic() + 30
        server.initialize(deadline)
        hooks = list_hooks(server, workspace, deadline)
        require({"sessionStart", "userPromptSubmit", "stop"} <= {hook["eventName"] for hook in hooks}
                and all(hook["trustStatus"] == "untrusted" for hook in hooks),
                "Чистый профиль не должен заранее доверять хукам")

    version = json.loads((package / ".codex-plugin/plugin.json").read_bytes())["version"]
    artifacts = root / "assets"
    tools = root / "tools"
    artifacts.mkdir()
    tools.mkdir()
    shutil.copyfile(archive, artifacts / archive.name)
    recorded = root / "downloads"
    sums = artifacts / "SHA256SUMS"
    expected = hashlib.sha256(archive.read_bytes()).hexdigest()
    runner = tools / "curl"
    runner.write_text(
        '#!/usr/bin/env python3\n'
        'import pathlib, shutil, sys\n'
        'args = sys.argv[1:]\n'
        f'url = next(arg for arg in args if arg.startswith({json.dumps(RELEASE+version+"/")}))\n'
        'assert args[args.index("--proto")+1] == "=https"\n'
        'assert args[args.index("--proto-redir")+1] == "=https"\n'
        'name = url.rsplit("/", 1)[1]\n'
        f'assert name in ("SHA256SUMS", {json.dumps(archive.name)})\n'
        f'with pathlib.Path({json.dumps(str(recorded))}).open("a") as log: print(name, file=log)\n'
        f'source = pathlib.Path({json.dumps(str(artifacts))})/name\n'
        'if not source.is_file(): sys.exit(22)\n'
        'shutil.copyfile(source, args[args.index("--output")+1])\n',
        encoding="utf-8",
    )
    runner.chmod(0o700)
    env["PATH"] = str(tools) + ":" + env["PATH"]
    env["PLUGIN_ROOT"] = str(package)

    def hook(event, **payload):
        return call(Path("/bin/sh"), [str(package / "hooks/memory.sh"), event], workspace, env, payload)

    vault_before = set(vault.rglob("*"))
    require(hook("UserPromptSubmit") == {} and not recorded.exists(),
            "Обычный хук не должен скачивать runtime")
    cache = profile / "fmem/runtime" / version / "x86_64-unknown-linux-gnu" / "fmem"
    require("дождитесь её выпуска" in hook("SessionStart").get("systemMessage", "") and not cache.exists(),
            "Неопубликованный выпуск должен объяснить, что делать, не устанавливая бинарник")
    sums.write_text(f"{'0'*64}  {archive.name}\n", encoding="ascii")
    fail = hook("SessionStart")
    require("systemMessage" in fail and not cache.exists(), "Несовпадающий архив не должен установиться")
    sums.write_text(f"{expected}  {archive.name}\n", encoding="ascii")
    require(hook("SessionStart") == {}, "Исправный архив не установился")
    with ZipFile(archive) as packed:
        require(cache.read_bytes() == packed.read("fmem"), "Установлен не бинарник из проверенного ZIP")
    changed = recorded.read_text(encoding="utf-8").splitlines()
    require(changed == ["SHA256SUMS"] + ["SHA256SUMS", archive.name] * 2, f"Неверные загрузки: {changed}")
    require(hook("SessionStart") == {} and recorded.read_text().splitlines() == changed,
            "Тёплый запуск повторно обратился к сети")
    require(set(vault.rglob("*")) == vault_before and not list(state.iterdir()),
            "Установка runtime не должна писать в память")
    cache.write_text("#!/bin/sh\nprintf '%s\\n' 'fmem 0.1.0'\n", encoding="ascii")
    sums.unlink()
    require("systemMessage" in hook("SessionStart") and not cache.exists(),
            "Повреждённый бинарник не должен оставаться доступным")
    failed = recorded.read_text().splitlines()
    require(hook("UserPromptSubmit") == {} and recorded.read_text().splitlines() == failed,
            "После обнаруженной поломки рабочий хук не должен скачивать или выполнять бинарник")
    sums.write_text(f"{expected}  {archive.name}\n", encoding="ascii")
    require(hook("SessionStart") == {}, "Кэш не восстановился после появления источника")
    with ZipFile(archive) as packed:
        require(cache.read_bytes() == packed.read("fmem"), "Повреждённый бинарник не заменён")
    changed = recorded.read_text().splitlines()

    call(cache, ["init", "--vault", str(vault), "--project", "fixture", "--mode", "auto"], workspace, env)
    candidate = staged_candidate("Артефакты прогонов")
    candidate["operations"][0]["operation_id"] = "fixture-seed"
    receipt = call(cache, ["commit"], workspace, env, candidate)["receipts"][0]
    result = hook("UserPromptSubmit", hook_event_name="UserPromptSubmit", cwd=str(workspace),
                  session_id="fixture", turn_id="plan", permission_mode="plan", prompt="Артефакты прогонов")
    context = result["hookSpecificOutput"]["additionalContext"]
    require(receipt["record_id"] in context and recorded.read_text().splitlines() == changed,
            "Установленный хук не прочитал тестовую память без сети")
    print(f"Git marketplace: {version}; pending release, checksum rejection, cold, warm and repaired cache, lexical recall; no model")


if __name__ == "__main__":
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--codex", required=True, type=Path)
    parser.add_argument("--archive", required=True, type=Path)
    parser.add_argument("--scratch-dir", type=Path)
    parser.add_argument("--source-ref", help="проверить опубликованный Git ref вместо локального зеркала")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="fmem-git-", dir=args.scratch_dir) as directory:
        check(args.codex.resolve(strict=True), args.archive.resolve(strict=True), Path(directory).resolve(), args.source_ref)
