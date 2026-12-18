"""Unit tests for i18n.py — string lookup, formatting safety, and static AST key validation."""

from __future__ import annotations

import ast
from pathlib import Path

import i18n

ROOT_DIR = Path(__file__).resolve().parent.parent
SOURCE_FILES = (
    "main.py",
    "downloader.py",
    "spotify_client.py",
    "config.py",
    "ui_helpers.py",
    "lyrics.py",
)


class TestTranslationLookup:
    """Tests for t(), get_language(), and set_language()."""

    def test_basic_lookup(self) -> None:
        assert i18n.t("app_title") == i18n.STRINGS["app_title"]
        assert i18n.t("public_mode") == "Public Mode"
        assert i18n.t("download_btn") == i18n.STRINGS["download_btn"]

    def test_formatting_with_kwargs(self) -> None:
        assert i18n.t("logged_in_as", name="Alice") == "Logged in as Alice"
        assert i18n.t("progress_downloaded", completed=3, total=10) == "3 / 10 downloaded"
        assert i18n.t("retry_failed_btn", count=4) == "🔁 Retry Failed (4)"

    def test_missing_key_falls_back_to_key(self) -> None:
        assert i18n.t("nonexistent_i18n_key_xyz") == "nonexistent_i18n_key_xyz"
        assert i18n.t("missing_with_args", count=5) == "missing_with_args"

    def test_bad_or_missing_format_kwargs_does_not_crash(self) -> None:
        # Missing required placeholder returns raw template safely
        assert i18n.t("logged_in_as", wrong_arg="Bob") == "Logged in as {name}"
        assert i18n.t("progress_downloaded", completed=1) == "{completed} / {total} downloaded"

    def test_language_is_permanently_english(self) -> None:
        assert i18n.get_language() == "en"
        i18n.set_language("nl")
        assert i18n.get_language() == "en"
        i18n.set_language("de")
        assert i18n.get_language() == "en"


class TestStaticI18nKeys:
    """Static AST check ensuring every literal t('key', ...) call exists in i18n.STRINGS."""

    def test_all_literal_t_calls_exist_in_strings_catalog(self) -> None:
        found_keys: list[tuple[str, int, str]] = []
        missing: list[str] = []

        for filename in SOURCE_FILES:
            filepath = ROOT_DIR / filename
            assert filepath.is_file(), f"Expected source file {filepath} to exist"
            tree = ast.parse(filepath.read_text(encoding="utf-8"), filename=str(filepath))

            for node in ast.walk(tree):
                if not isinstance(node, ast.Call):
                    continue
                is_t_call = (
                    (isinstance(node.func, ast.Name) and node.func.id == "t")
                    or (isinstance(node.func, ast.Attribute) and node.func.attr == "t")
                )
                if not is_t_call or not node.args:
                    continue
                first_arg = node.args[0]
                if isinstance(first_arg, ast.Constant) and isinstance(first_arg.value, str):
                    key = first_arg.value
                    found_keys.append((filename, node.lineno, key))
                    if key not in i18n.STRINGS:
                        missing.append(f"{filename}:{node.lineno} -> {key!r}")

        assert len(found_keys) > 20, "Expected to inspect a meaningful number of t() calls"
        assert missing == [], f"Undefined i18n keys referenced in source: {missing}"
