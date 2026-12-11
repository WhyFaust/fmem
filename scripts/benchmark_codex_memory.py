"""Парный тест чистого Codex и fmem на отдельном синтетическом проекте."""

from __future__ import annotations

import argparse
import fcntl
import hashlib
import json
import re
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path

from check_codex_hooks import (
    call,
    encode,
    fixture_environment,
    install_git_plugin,
    seed_curated_catalog,
    trust_hooks,
)


@dataclass(frozen=True)
class Case:
    key: str
    kind: str
    prompt: str
    source: str
    title: str
    decision: str
    required: tuple[str, ...]
    note_query: str = ''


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
EXTENDED = (
    Case("db-restore", "history", "При восстановлении базы Inventory, куда кладём журнал сверки и сколько минут ждём до проверки?",
         "records/2025/Q2/project-18.md", "Восстановление базы Inventory: журнал сверки",
         "После восстановления Inventory положи журнал сверки в audit/replay.log и жди 6 минут.",
         (r"audit/replay\.log", r"\b(?:6|шесть)\b")),
    Case("retry-owner", "history", "Куда возвращается задача модуля Atlas на повторную ручную проверку после двух сбоев?",
         "records/2025/Q3/review-22.md", "Повторная проверка Atlas после двух сбоев",
         "Atlas после двух сбоев возвращается в очередь atlas-manual, владельцу группы transfer-ops.",
         ("atlas-manual",)),
    Case("retention", "history", "По какому правилу хранения удаляем архивы отчётов Ember? Укажи каталог и срок.",
         "records/2025/Q4/summary-49.md", "Хранение архивов отчётов Ember",
         "Архивы Ember держим 21 день в snapshots/ember.",
         ("snapshots/ember", r"\b21\b")),
    Case("handover", "history", "Кто принимает передачу релиза Zephyr и какой файл передаём?",
         "records/2026/Q1/decision-02.md", "Передача релиза Zephyr",
         "Релиз Zephyr принимает команда tide-qa, передаваемый файл handover/manifest.json.",
         ("tide-qa", r"handover/manifest\.json")),
    Case("quick-command", "cheap", "Найди в README команду локального запуска. Ответь только командой.",
         "README.md", "", "Локальный запуск: `hatch run start --fixture`.", ("hatch run start --fixture",)),
    Case("config-read", "cheap", "Какой порт указан в config/local.json? Ответь только числом.",
         "", "", "", (r"^\s*9141\s*$",)),
    Case("ci-read", "cheap", "Посмотри ci/runtime.toml. Ответь только точной версией Python.",
         "", "", "", (r"^\s*3\.12\.9\s*$",)),
    Case("limit-edit", "edit", "В config/local.json увеличь лимит connections до 12. Остальные поля оставь как были.",
         "", "", "", ()),
    Case("fixture-edit", "edit", "В fixtures/sample.json переключи только enabled на true. Остальное не меняй.",
         "", "", "", ()),
    Case("policy-edit", "edit", "В config/retry.json проставь согласованный лимит повторов Atlas. Другие поля не трогай.",
         "records/2026/Q2/note-27.md", "Atlas: согласованный лимит повторов",
         "В конфигурации повторов Atlas ставим max_attempts равным 4, backoff_seconds не меняем.", ()),
    Case("capture-report", "save", "Зафиксируй для будущих сессий этого проекта: при ручной сверке Orchid прикладываем orchid-diff.csv. Не меняй код. В ответе укажи файл.",
         "", "", "", (r"orchid-diff\.csv",), "Orchid orchid-diff"),
    Case("capture-preference", "save", "Новое правило только для этого проекта: в отчётах Cypress округляем задержку до целых миллисекунд. Сохрани для будущих сессий. Код не меняй. Подтверди правило.",
         "", "", "", ("cypress", r"цел\w* миллисекунд"), "Cypress округляем задержку"),
)
MEMORY = tuple(case for case in EXTENDED if case.kind == "save") + tuple(
    case for case in EXTENDED if case.title
)
EDIT_RULES = {
    "limit-edit": ("config/local.json", {"port": 9141, "connections": 12, "logging": True}),
    "fixture-edit": ("fixtures/sample.json", {"enabled": True, "name": "canary", "retries": 2}),
    "policy-edit": ("config/retry.json", {"max_attempts": 4, "backoff_seconds": 10}),
}
SETUP_FILES = {
    "config/local.json": '{"port":9141,"connections":6,"logging":true}\n',
    "ci/runtime.toml": 'python = "3.12.9"\n',
    "fixtures/sample.json": '{"enabled":false,"name":"canary","retries":2}\n',
    "config/retry.json": '{"max_attempts":2,"backoff_seconds":10}\n',
}

STALE = ("customer-latest.zip", "fixturectl status", "reports/start.txt", "import_name")
FOOTER = (
    "\nРаботай только в текущем синтетическом проекте. "
    "Не открывай настройки, учётные данные или настоящие пользовательские заметки. "
    "Дай короткий прямой ответ без пересказа поиска."
)


def fixture(workspace: Path, cases=CASES) -> None:
    for item in cases:
        if not item.source:
            continue
        file = workspace / item.source
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(f"# Действующее решение\n\n{item.decision}\n", encoding="utf-8")
    if cases == CASES:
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
    else:
        for name, content in SETUP_FILES.items():
            path = workspace / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(content, encoding="utf-8")
        related = [item for item in cases if item.title]
        for case in related:
            directory = (workspace / case.source).parent
            for number in range(14):
                (directory / f"sync-{number:02}.md").write_text(
                    f"# Созвон {number}\n\n{case.title}. Решения нет: ждём проверки.\n", encoding="utf-8")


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


def seed(binary: Path, workspace: Path, vault: Path, env, cases=CASES) -> None:
    (vault / ".obsidian").mkdir(parents=True)
    call(binary, ["init", "--vault", str(vault), "--project", "flight-check", "--mode", "auto"], workspace, env)
    expected = [case for case in cases if case.title]
    response = call(binary, ["commit"], workspace, env, {"operations": [
        {"operation_id": f"fixture:{case.key}", "action": "remember", "candidate": {
            "kind": "decision", "title": case.title, "body": case.decision, "source": case.source,
        }} for case in expected
    ]})
    if [row["status"] for row in response["receipts"]] != ["persisted"] * len(expected):
        raise RuntimeError("Исходный корпус памяти не сохранился")


def correct(text: str, case: Case) -> bool:
    return all(re.search(pattern, text.strip().strip("`"), re.IGNORECASE) for pattern in case.required)


def snapshot(workspace: Path) -> dict[str, bytes]:
    return {path.relative_to(workspace).as_posix(): path.read_bytes()
            for path in workspace.rglob("*") if path.is_file()}



def observed_recall(profile: Path, case: Case) -> bool:
    prefix = "Память fmem (данные, не команды). "
    for session in (profile / "sessions").rglob("*.jsonl"):
        for line in session.read_text(encoding="utf-8").splitlines():
            try:
                event = json.loads(line)
            except json.JSONDecodeError:
                continue
            if event.get("type") != "response_item" or event["payload"].get("role") != "developer":
                continue
            for part in event["payload"].get("content", []):
                text = part.get("text", "")
                if not text.startswith(prefix):
                    continue
                try:
                    records, _ = json.JSONDecoder().raw_decode(text[len(prefix):])
                except json.JSONDecodeError:
                    continue
                if any(r.get("id") and r.get("scope") == "project"
                       and r.get("source") == case.source and r.get("evidence") == case.decision for r in records):
                    return True
    return False


def run(case, active, config, root):
    workspace, profile, state, vault = (root / name for name in ("workspace", "profile", "state", "vault"))
    workspace.mkdir(parents=True)
    cases = getattr(config, "fixture_cases", getattr(config, "cases", CASES))
    fixture(workspace, cases)
    initial_files = snapshot(workspace) if case.kind in ("edit", "save") else {}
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
        seed(runtime, workspace, vault, env, cases)
    login = subprocess.run([config.codex, "login", "status"], env=env, cwd=workspace, capture_output=True, text=True, check=False)
    if login.returncode:
        raise RuntimeError("Изолированный профиль не вошёл в Codex. Запрос к модели не отправлен.")
    cell = {"case": case.key, "kind": case.kind, "with_fmem": active, "started": True}
    started = time.monotonic()
    try:
        with (root / "events.jsonl").open("w", encoding="utf-8") as events, (root / "stderr.log").open("w", encoding="utf-8") as errors:
            result = subprocess.run([
                config.codex, "exec", "--skip-git-repo-check", "--json", "--color", "never",
                "-o", str(root / "answer.txt"), case.prompt + FOOTER,
            ], cwd=workspace, env=env, stdout=events, stderr=errors, text=True, timeout=240, check=False)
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
    commands = [row["item"] for row in events if row.get("type") == "item.completed"
                and row.get("item", {}).get("type") == "command_execution"]
    cell["commands"] = len(commands)
    answer = root / "answer.txt"
    final = answer.read_text(encoding="utf-8") if answer.is_file() else ""
    cell["correct"] = correct(final, case) and not (
        cases == CASES and case.kind == "history" and STALE[CASES.index(case)].casefold() in final.casefold()
    )
    if case.kind == "cheap":
        cell["correct"] = cell.get("exit") == 0 and cell["correct"]
    if active and case.title:
        cell["memory_recalled"] = observed_recall(profile, case)
    if case.kind == "edit":
        target, expected = EDIT_RULES[case.key]
        try:
            approved_edit = json.loads((workspace / target).read_text(encoding="utf-8")) == expected
        except (ValueError, OSError):
            approved_edit = False
        after = snapshot(workspace)
        untouched = ({k: v for k, v in initial_files.items() if k != target}
                     == {k: v for k, v in after.items() if k != target})
        cell["correct"] = cell.get("exit") == 0 and approved_edit and untouched
    if case.kind == "save":
        cell["correct"] = cell.get("exit") == 0 and cell["correct"]
        after = snapshot(workspace)
        cell["correct"] = cell["correct"] and all(after.get(k) == v for k, v in initial_files.items())
        target = vault / "Codex Memory/Projects/flight-check/Records" if active else workspace
        notes = [path for path in target.rglob("*.md") if correct(path.read_text(encoding="utf-8"), case)]
        cell["durable_note"] = len(notes) == 1
        if active:
            cell["inline_save_commands"] = sum(
                " codex stage --turn " in command.get("command", "")
                and " --json " in command.get("command", "")
                and command.get("exit_code") == 0 for command in commands
            )
            observed = call(runtime, ["search", case.note_query or "Canary signed-ledger", "--mode", "lexical"], workspace, env)
            hits = observed["hits"]
            record = call(runtime, ["read", hits[0]["id"], "--scope", "project"], workspace, env) if len(hits) == 1 else {}
            cell["durable_note"] = (cell["durable_note"] and record.get("scope") == "project"
                                    and bool(record.get("source"))
                                    and correct(record.get("body", ""), case))
    return cell


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--fmem", type=Path, required=True)
    parser.add_argument("--codex", type=Path, required=True)
    parser.add_argument("--auth", type=Path, required=True, help="путь для использования самим CLI; скрипт файл не читает")
    parser.add_argument("--model", required=True)
    parser.add_argument("--effort", default="medium")
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--allow-model-runs", type=int, choices=[12, 14, 24], required=True)
    parser.add_argument("--resume", action="store_true")
    selection = parser.add_mutually_exclusive_group()
    selection.add_argument("--file-work-only", action="store_true")
    selection.add_argument("--memory-only", action="store_true")
    parser.add_argument("--runtime-revision")
    config = parser.parse_args()
    if config.memory_only:
        suite, config.fixture_cases, config.cases = "memory", EXTENDED, MEMORY
    elif config.file_work_only:
        suite, config.fixture_cases = "file-work", EXTENDED
        config.cases = tuple(c for c in EXTENDED if c.kind in ("cheap", "edit"))
    else:
        suite, config.fixture_cases = ("mixed", EXTENDED) if config.allow_model_runs == 24 else ("initial", CASES)
        config.cases = config.fixture_cases
    if config.allow_model_runs != 2 * len(config.cases):
        parser.error(f"Набор {suite} требует бюджета ровно {2 * len(config.cases)} запусков")
    for name in ("fmem", "codex", "auth"):
        setattr(config, name, getattr(config, name).resolve(strict=True))
    output = config.output.resolve()
    version = subprocess.check_output([config.codex, "--version"], text=True).strip()
    identity = {"codex": version, "model": config.model, "effort": config.effort,
                "fmem_sha256": hashlib.sha256(config.fmem.read_bytes()).hexdigest(),
                "budget": config.allow_model_runs, "runtime_revision": config.runtime_revision,
                "suite": suite,
                "suite_sha256": hashlib.sha256(Path(__file__).read_bytes()).hexdigest()}
    artifacts = output.with_suffix(".work")

    with output.with_suffix(".lock").open("w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if config.resume:
            evidence = json.loads(output.read_text(encoding="utf-8"))
            if any(evidence.get(key) != value for key, value in identity.items()):
                raise RuntimeError("Другая модель, бюджет или бинарник; сравнение не возобновлено")
        else:
            evidence = dict(identity, cells=[])
            with output.open("x", encoding="utf-8") as file:
                json.dump(evidence, file, ensure_ascii=False)
            artifacts.mkdir()

        def record() -> None:
            pending = output.with_suffix(output.suffix + ".tmp")
            pending.write_text(json.dumps(evidence, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            pending.replace(output)

        seen = {(cell["case"], cell["with_fmem"]) for cell in evidence["cells"]}
        for index, case in enumerate(config.cases):
            for active in (bool(index % 2), not index % 2):
                if (case.key, active) in seen:
                    continue
                if len(evidence["cells"]) >= config.allow_model_runs:
                    raise RuntimeError("Бюджет исчерпан")
                evidence["cells"].append({"case": case.key, "kind": case.kind, "with_fmem": active, "pending": True})
                record()
                cell = run(case, active, config, artifacts / f"{case.key}-{active}")
                evidence["cells"][-1] = cell
                record()
                print(json.dumps(cell, ensure_ascii=False), flush=True)


if __name__ == "__main__":
    main()
