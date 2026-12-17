"""Check a custom LearnWeave repository against the storage contract.

Runs every promise in ``assets/test_repository_contract.py`` against fresh
repositories built by your factory, a zero-argument callable:

    python scripts/check_repository.py my_store:factory
    python scripts/check_repository.py my_store:factory --path src --json

Exit codes: 0 every promise held, 1 a promise was broken, 2 the factory could
not be loaded or did not build a `Repository`.
"""

from __future__ import annotations

import argparse
import asyncio
import importlib
import importlib.util
import json
import sys
from pathlib import Path

CONTRACT = Path(__file__).resolve().parent.parent / "assets" / "test_repository_contract.py"


def load_contract():
    spec = importlib.util.spec_from_file_location("learnweave_repository_contract", CONTRACT)
    if spec is None or spec.loader is None:
        raise ImportError(f"cannot load {CONTRACT}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def load_factory(target: str, path: str | None):
    from learnweave.repositories import Repository

    module_name, _, attribute = target.partition(":")
    if not module_name or not attribute:
        raise ValueError(f"expected module:factory, got {target!r}")
    if path is not None:
        sys.path.insert(0, str(Path(path).resolve()))
    factory = getattr(importlib.import_module(module_name), attribute)
    if not callable(factory):
        raise TypeError(f"{target} is not callable")
    sample = factory()
    if not isinstance(sample, Repository):
        raise TypeError(f"{target}() returned {type(sample).__name__}, not a Repository")
    return factory, sample.durability.value


def main() -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("factory", help="module:callable returning a new repository")
    parser.add_argument("--path", help="directory to add to the import path")
    parser.add_argument("--json", action="store_true", help="Print one JSON object to stdout.")
    arguments = parser.parse_args()
    try:
        factory, durability = load_factory(arguments.factory, arguments.path)
    except Exception as error:  # any import or construction failure is exit 2
        message = f"cannot use {arguments.factory}: {type(error).__name__}: {error}"
        if arguments.json:
            print(json.dumps({"ok": False, "summary": message, "checks": []}, indent=2))
        else:
            print(f"FAIL  {message}")
        return 2

    checks = []
    for promise in load_contract().PROMISES:
        try:
            asyncio.run(promise(factory))
        except Exception as error:  # a broken promise is reported, then the next one runs
            reason = str(error) or "assertion failed"
            checks.append(
                {
                    "status": "FAIL",
                    "promise": promise.__name__,
                    "error": f"{type(error).__name__}: {reason}",
                }
            )
        else:
            checks.append({"status": "PASS", "promise": promise.__name__})
    failed = sum(check["status"] == "FAIL" for check in checks)
    summary = (
        f"All {len(checks)} promises held (durability: {durability})."
        if not failed
        else f"{failed} of {len(checks)} promise(s) broken."
    )
    if arguments.json:
        print(json.dumps({"ok": not failed, "summary": summary, "checks": checks}, indent=2))
    else:
        for check in checks:
            detail = f": {check['error']}" if "error" in check else ""
            print(f"{check['status']}  {check['promise']}{detail}")
        print(summary)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
