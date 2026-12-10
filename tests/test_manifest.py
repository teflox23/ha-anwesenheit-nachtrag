"""Manifest, translation, and privacy checks in the style of hassfest."""

from __future__ import annotations

import json
from pathlib import Path
import re

ROOT = Path(__file__).resolve().parents[1]
COMPONENT = ROOT / "custom_components" / "anwesenheit_nachtrag"
ALLOWED_MACS = {"02:00:00:00:00:01", "02:00:00:00:00:02"}
MAC_RE = re.compile(r"\b[0-9A-Fa-f]{2}(?::[0-9A-Fa-f]{2}){5}\b")
IP_RE = re.compile(r"\b(?:\d{1,3}\.){3}\d{1,3}\b")
EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")


def _flatten(value: object, prefix: str = "") -> set[str]:
    if isinstance(value, dict):
        keys: set[str] = set()
        for key, item in value.items():
            path = f"{prefix}.{key}" if prefix else key
            keys |= _flatten(item, path)
        return keys
    return {prefix}


def _text_files() -> list[Path]:
    files: list[Path] = []
    for path in ROOT.rglob("*"):
        if not path.is_file():
            continue
        if any(part in {".git", ".venv", "__pycache__", ".pytest_cache"} for part in path.parts):
            continue
        if path.suffix in {".png", ".pyc"}:
            continue
        files.append(path)
    return files


def test_manifest_and_hacs() -> None:
    """The marketplace metadata matches the integration."""
    manifest = json.loads((COMPONENT / "manifest.json").read_text(encoding="utf-8"))
    hacs = json.loads((ROOT / "hacs.json").read_text(encoding="utf-8"))
    assert manifest["domain"] == "anwesenheit_nachtrag"
    assert manifest["name"] == hacs["name"] == "Anwesenheit Nachtrag"
    assert manifest["config_flow"] is True
    assert manifest["iot_class"] == "local_polling"
    assert manifest["integration_type"] == "service"
    assert manifest["codeowners"] == []
    assert manifest["requirements"] == ["fritzconnection[qr]==1.15.1"]
    assert manifest["version"] == "0.1.0"
    assert manifest["after_dependencies"] == ["recorder"]
    documentation = manifest["documentation"]
    assert documentation.startswith("https://")
    assert manifest["issue_tracker"] == documentation.rstrip("/") + "/issues"
    assert hacs["homeassistant"] == "2026.12.0"


def test_translations_match_strings() -> None:
    """English and German expose the same keys as strings.json."""
    strings = json.loads((COMPONENT / "strings.json").read_text(encoding="utf-8"))
    english = json.loads((COMPONENT / "translations" / "en.json").read_text(encoding="utf-8"))
    german = json.loads((COMPONENT / "translations" / "de.json").read_text(encoding="utf-8"))
    assert _flatten(strings) == _flatten(english) == _flatten(german)
    assert strings == english


def test_tree_has_only_neutral_examples() -> None:
    """MAC, IP, and email literals in the tree stay inside the sample set."""
    for path in _text_files():
        text = path.read_text(encoding="utf-8", errors="replace")
        found = {match.group(0).lower() for match in MAC_RE.finditer(text)}
        unexpected = found - ALLOWED_MACS
        assert not unexpected, f"{path} has {unexpected}"
        assert IP_RE.search(text) is None, path
        assert EMAIL_RE.search(text) is None, path
