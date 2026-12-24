import ast
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent / "src" / "leyes_pe"
PROTECTED = ("engine", "retrieval", "indexing", "validity", "ingestion", "db")


def _imports_of(file_path: Path) -> set[str]:
    tree = ast.parse(file_path.read_text(encoding="utf-8"))
    modules: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            modules.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            modules.add(node.module)
    return modules


def test_the_engine_does_not_import_from_api():
    culprits = []
    for folder in PROTECTED:
        for file_path in (ROOT / folder).rglob("*.py"):
            if any(
                m == "leyes_pe.api" or m.startswith("leyes_pe.api.") for m in _imports_of(file_path)
            ):
                culprits.append(str(file_path))
    assert culprits == [], f"La API es un consumidor del motor, nunca al revés: {culprits}"


def test_the_api_uses_the_engine_only_through_its_facade():
    culprits = []
    for file_path in (ROOT / "api").rglob("*.py"):
        culprits += [
            f"{file_path.name}: {module}"
            for module in sorted(_imports_of(file_path))
            if module.startswith("leyes_pe.engine.")
        ]
    assert culprits == [], (
        f"La API consume el motor por su fachada (`engine/__init__.py`): {culprits}"
    )


def test_api_exists_as_a_package():
    import leyes_pe.api  # noqa: F401
