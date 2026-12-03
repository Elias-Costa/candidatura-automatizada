"""Verifica a compilação dos arquivos Python afetados por um apply_patch."""

import json
import sys
from pathlib import Path
from traceback import format_exception_only


PATCH_HEADERS = {"*** Add File", "*** Update File", "*** Delete File", "*** Move to"}
PROJECT_ROOT = Path(__file__).resolve().parents[1]


def python_paths(patch: str, directory: Path) -> list[Path]:
    paths = set()
    for line in patch.split("\n"):
        header, _, filename = line.partition(": ")
        filename = filename.strip()
        if header not in PATCH_HEADERS or Path(filename).suffix.lower() != ".py":
            continue

        path = (directory / filename).resolve()
        if path.is_relative_to(PROJECT_ROOT):
            paths.add(path)
    return sorted(paths)


def main() -> None:
    event = json.load(sys.stdin.buffer)
    if event.get("tool_name") != "apply_patch":
        return

    directory = Path(event.get("tool_cwd") or event["cwd"])
    paths = python_paths(event["tool_input"]["command"], directory)
    if not paths:
        return

    errors = []
    compiled = 0
    for path in paths:
        relative_path = path.relative_to(PROJECT_ROOT)
        try:
            source = path.read_bytes()
            compile(source, str(relative_path), "exec", dont_inherit=True)
        except FileNotFoundError:
            # O caminho pode ter sido removido ou renomeado pelo patch.
            continue
        except (SyntaxError, OSError, ValueError) as error:
            details = "".join(format_exception_only(error)).rstrip()
            errors.append(f"{relative_path}\n{details}")
        else:
            compiled += 1

    if errors:
        reason = "Falha na verificação de Python.\n" + "\n".join(errors)
        print(json.dumps({"decision": "block", "reason": reason}))
        return

    message = f"Verificação de Python concluída. Arquivos compilados: {compiled}."
    print(json.dumps({
        "hookSpecificOutput": {
            "hookEventName": "PostToolUse",
            "additionalContext": message,
        }
    }))


if __name__ == "__main__":
    main()
