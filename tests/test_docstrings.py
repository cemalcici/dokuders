"""Kaynak ve test kodunda docstring kapsamının korunmasını denetler."""

import ast
from pathlib import Path


def test_python_definitions_have_docstrings():
    """Her Python modülünün, sınıfının ve fonksiyonunun docstring içerdiğini doğrular.

    AST, modülleri import etmeden iç içe tanımlara ulaşır. Böylece denetim
    servis başlatmadan çalışır ve bütün eksikleri tek seferde gösterir.
    """
    root = Path(__file__).resolve().parents[1]
    missing = []
    definitions = (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)

    # Dosya sırasını sabitleyerek hata listesinin çalıştırmalar arasında aynı kalmasını sağla.
    for directory in (root / "src" / "dokuders", root / "tests"):
        for path in sorted(directory.rglob("*.py")):
            tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
            # AST içinde dolaşarak metotları ve test içindeki yardımcıları da denetle.
            for node in ast.walk(tree):
                if isinstance(node, definitions) and not (ast.get_docstring(node) or "").strip():
                    line = getattr(node, "lineno", 1)
                    name = getattr(node, "name", "modül")
                    missing.append(f"{path.relative_to(root)}:{line}: {name}")

    # Tek düzeltme turunda bütün eksiklere gidilebilmesi için dosya ve satır bilgisi ver.
    assert not missing, "Docstring eksikleri:\n" + "\n".join(missing)
