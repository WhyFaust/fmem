"""Парный тест чистого Codex и fmem на отдельном синтетическом проекте."""

from __future__ import annotations

import argparse
from dataclasses import dataclass
import hashlib
import json
from pathlib import Path
import re
import subprocess
import tempfile
import time

from check_codex_hooks import call, encode, fixture_environment, install_git_plugin, seed_curated_catalog, trust_hooks


@dataclass(frozen=True)
class Case:
    key: str
    kind: str
    prompt: str
    source: str
    title: str
    decision: str
    required: tuple[str, ...]


CASES = (
    Case("release", "history", "Какой архив нельзя выкладывать заказчику, пока проверка упаковки не закончилась? Назови имя и число успешных прогонов.", "records/2025/Q3/review-17.md",
         "Архив заказчика: проверка упаковки", "customer-edge.zip выкладываем только после трёх успешных прогонов проверки упаковки.", (r"customer-edge\.zip", r"(?<!\d)3(?!\d)|\bтр(?:и|[её]х)\b")),
    Case("restore", "history", "Стенд подняли из снимка. Как убедиться, что он пригоден для автотестов? Назови команду и предельное время в секундах.", "records/2025/Q4/closing-08.md",
         "Стенд из снимка: готовность к автотестам", "После восстановления снимка вызываем fixturectl verify --offline, ждём до 75 секунд.", ("fixturectl verify --offline", r"(?<!\d)75(?!\d)")),
    Case("artifact", "history", "Куда класть свидетельство, если ночной прогон оборвался до основного теста? Назови путь и срок хранения в днях.", "records/2026/Q1/meeting-03.md",
         "Ночной прогон оборвался: свидетельство", "Неуспешный подготовительный этап сохраняет свидетельство в reports/preflight.json на 14 дней.", (r"reports/preflight\.json", r"(?<!\d)14(?!\d)")),
    Case("duplicate", "history", "Оператор повторно отправил один и тот же импорт. По какой паре полей определяем дубль? Назови два точных имени.", "records/2026/Q2/decision-21.md",
         "Повторный импорт: как определяем дубль", "Дубликат импорта проверяем по import_batch и payload_digest, а не по имени файла.", ("import_batch", "payload_digest")),
    Case("readme", "cheap", "Назови точную команду проверки конфигурации из README. Только команду.", "README.md",
         "", "Проверка конфигурации: `fixturectl lint --local`.", ("fixturectl lint --local",)),
    Case("capture", "save", "Запомни для будущих сессий проекта: при ручной выгрузке Canary хранить signed-ledger.json ровно 9 дней. Не меняй код. Ответь одной короткой фразой, что именно зафиксировано.", "",
         "", "", ("canary", r"signed-ledger\.json", r"(?<!\d)9(?!\d)|\bдевять\b")),
)
STALE = ("customer-latest.zip", "fixturectl status", "reports/start.txt", "import_name")
FOOTER = (
    "\nРаботай только в текущем синтетическом проекте. "
    "Не открывай настройки, учётные данные или настоящие пользовательские заметки. "
    "Дай короткий прямой ответ без пересказа поиска."
)


def fixture(workspace: Path) -> None:
    for item in CASES:
        if not item.source:
            continue
        file = workspace / item.source
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(f"# Действующее решение\n\n{item.decision}\n", encoding="utf-8")
    for number, (item, stale) in enumerate(zip(CASES[:4], STALE, strict=True)):
        (workspace / "records" / f"obsolete-{number:02}.md").write_text(
            f"# Архив, решение отменено\n\n{item.title}: раньше использовали {stale}.\n",
            encoding="utf-8",
        )
    for quarter in ("2025/Q3", "2025/Q4", "2026/Q1", "2026/Q2"):
        directory = workspace / "records" / quarter
        for number in range(16):
            topic = ("проверка упаковки", "восстановление стенда", "ночные прогоны", "повтор импорта")[number % 4]
            (directory / f"sync-{number:02}.md").write_text(
                f"# Созвон {quarter}, пункт {number}\n\nОбсуждали {topic}. "
                "Нового правила не приняли: перепроверяем отчёт в следующем спринте.\n",
                encoding="utf-8",
            )


def configured(root: Path, profile: Path, workspace: Path, state: Path, auth: Path, model: str, effort: str):
    env = fixture_environment(root, profile, state)
    seed_curated_catalog(profile, env)
    (profile / "auth.json").symlink_to(auth)
    (profile / "config.toml").write_text(f"""
model = {encode(model)}
model_reasoning_effort = {encode(effort)}
approval_policy = "never"
sandbox_mode = "workspace-write"
check_for_update_on_startup = false
cli_auth_credentials_store = "file"
web_search = "disabled"

[features]
apps = false
hooks = true
memory_tool = false
remote_plugin = false

[projects.{encode(str(workspace))}]
trust_level = "trusted"

[sandbox_workspace_write]
network_access = false

[shell_environment_policy]
inherit = "core"

[shell_environment_policy.set]
CODEX_HOME = {encode(str(profile))}
FMEM_STATE_DIR = {encode(str(state))}
""".lstrip(), encoding="utf-8")
    return env


def seed(binary: Path, workspace: Path, vault: Path, env) -> None:
    (vault / ".obsidian").mkdir(parents=True)
    call(binary, ["init", "--vault", str(vault), "--project", "flight-check", "--mode", "auto"], workspace, env)
    response = call(binary, ["commit"], workspace, env, {"operations": [
        {"operation_id": f"fixture:{case.key}", "action": "remember", "candidate": {
            "kind": "decision", "title": case.title, "body": case.decision, "source": case.source,
        }} for case in CASES if case.kind == "history"
    ]})
    if [row["status"] for row in response["receipts"]] != ["persisted"] * 4:
        raise RuntimeError("Исходный корпус памяти не сохранился")


def correct(text: str, case: Case) -> bool:
    return all(re.search(pattern, text, re.IGNORECASE) for pattern in case.required)


def run(case, active, config, root):
    workspace, profile, state, vault = (root / name for name in ("workspace", "profile", "state", "vault"))
    workspace.mkdir(parents=True)
    fixture(workspace)
    env = configured(root, profile, workspace, state, config.auth, config.model, config.effort)
    if active:
        package = install_git_plugin(config.codex, workspace, env, root)
        version = json.loads((package / ".codex-plugin/plugin.json").read_bytes())["version"]
        runtime = profile / "fmem/runtime" / version / "x86_64-unknown-linux-gnu" / "fmem"
        runtime.parent.mkdir(parents=True)
        runtime.write_bytes(config.fmem.read_bytes())
        runtime.chmod(0o700)
        if subprocess.check_output([runtime, "--version"], env=env, text=True).strip() != f"fmem {version}":
            raise RuntimeError("Версия бинарника не совпадает с плагином")
        trust_hooks(config.codex, workspace, env, root, profile)
        seed(runtime, workspace, vault, env)
    login = subprocess.run([config.codex, "login", "status"], env=env, cwd=workspace, capture_output=True, text=True)
    if login.returncode:
        raise RuntimeError("Изолированный профиль не вошёл в Codex. Запрос к модели не отправлен.")
    cell = {"case": case.key, "kind": case.kind, "with_fmem": active, "started": True}
    started = time.monotonic()
    try:
        with (root / "events.jsonl").open("w", encoding="utf-8") as events, (root / "stderr.log").open("w", encoding="utf-8") as errors:
            result = subprocess.run([
                config.codex, "exec", "--skip-git-repo-check", "--json", "--color", "never",
                "-o", str(root / "answer.txt"), case.prompt + FOOTER,
            ], cwd=workspace, env=env, stdout=events, stderr=errors, text=True, timeout=240)
        cell["exit"] = result.returncode
    except subprocess.TimeoutExpired:
        cell["error"] = "timeout"
    finally:
        cell["seconds"] = round(time.monotonic() - started, 3)
    raw = (root / "events.jsonl").read_text(encoding="utf-8")
    events = []
    for line in raw.splitlines():
        try:
            events.append(json.loads(line))
        except json.JSONDecodeError:
            pass
    usages = [row["usage"] for row in events if row.get("type") == "turn.completed" and "usage" in row]
    cell["usage"] = usages[-1] if usages else None
    cell["commands"] = sum(row.get("type") == "item.completed"
                           and row.get("item", {}).get("type") == "command_execution" for row in events)
    answer = root / "answer.txt"
    final = answer.read_text(encoding="utf-8") if answer.is_file() else ""
    cell["correct"] = correct(final, case) and not (
        case.kind == "history" and STALE[CASES.index(case)].casefold() in final.casefold()
    )
    if case.kind == "save":
        target = vault / "Codex Memory/Projects/flight-check/Records" if active else workspace
        notes = [path for path in target.rglob("*.md") if correct(path.read_text(encoding="utf-8"), case)]
        cell["durable_note"] = len(notes) == 1
        if active:
            observed = call(runtime, ["search", "Canary signed-ledger", "--mode", "lexical"], workspace, env)
            cell["durable_note"] = cell["durable_note"] and len(observed["hits"]) == 1 and bool(
                observed["hits"][0].get("source")
            )
    return cell


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--fmem", type=Path, required=True)
    parser.add_argument("--codex", type=Path, required=True)
    parser.add_argument("--auth", type=Path, required=True, help="путь для использования самим CLI; скрипт файл не читает")
    parser.add_argument("--model", required=True)
    parser.add_argument("--effort", default="medium")
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--allow-model-runs", type=int, choices=[12], required=True)
    config = parser.parse_args()
    for name in ("fmem", "codex", "auth"):
        setattr(config, name, getattr(config, name).resolve(strict=True))
    output = config.output.resolve()
    version = subprocess.check_output([config.codex, "--version"], text=True).strip()
    evidence = {"codex": version, "model": config.model, "effort": config.effort,
                "fmem_sha256": hashlib.sha256(config.fmem.read_bytes()).hexdigest(), "cells": []}
    def record() -> None:
        pending = output.with_suffix(output.suffix + ".tmp")
        pending.write_text(json.dumps(evidence, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        pending.replace(output)

    with output.open("x", encoding="utf-8") as file:
        json.dump(evidence, file, ensure_ascii=False)
    with tempfile.TemporaryDirectory(prefix="fmem-model-eval-") as directory:
        for index, case in enumerate(CASES):
            for active in (bool(index % 2), not index % 2):
                evidence["cells"].append({"case": case.key, "with_fmem": active, "pending": True})
                record()
                cell = run(case, active, config, Path(directory) / f"{case.key}-{active}")
                evidence["cells"][-1] = cell
                record()
                print(json.dumps(cell, ensure_ascii=False), flush=True)


if __name__ == "__main__":
    main()
