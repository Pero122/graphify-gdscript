"""Tests for ``.gd`` (Godot GDScript) extraction.

GDScript is loaded from ``tree-sitter-language-pack`` (no standalone wheel
exists). The grammar shape: ``function_definition`` (name/body), inner
``class_definition`` (name/class_body), ``call`` (function field),
``extends_statement``/``class_name_statement`` for script identity, plus
``signal_statement``, annotated ``variable_statement`` (``@export``), and
``preload``/``load`` resource deps that this extractor models explicitly.
"""
from __future__ import annotations

from pathlib import Path

from graphify.detect import CODE_EXTENSIONS
from graphify.extract import _make_id, extract_gdscript


def _write(path: Path, body: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(body, encoding="utf-8")
    return path


def _labels(result: dict) -> set[str]:
    return {str(n.get("label") or "") for n in result.get("nodes", [])}


def _targets(result: dict, *, relation: str | None = None) -> set[str]:
    return {
        str(e.get("target") or "")
        for e in result.get("edges", [])
        if relation is None or e.get("relation") == relation
    }


def _edges(result: dict, relation: str) -> set[tuple[str, str]]:
    return {
        (str(e.get("source") or ""), str(e.get("target") or ""))
        for e in result.get("edges", [])
        if e.get("relation") == relation
    }


# ── core: extension registration, functions, calls, inner classes ────────────

def test_gd_is_in_code_extensions():
    assert ".gd" in CODE_EXTENSIONS


def test_function_definitions_become_nodes(tmp_path):
    gd = _write(
        tmp_path / "lead_aim.gd",
        "extends Node\n"
        "\n"
        "func _ready() -> void:\n"
        "\t_aim()\n"
        "\n"
        "func _aim() -> void:\n"
        "\tvar t := _bounce_off(Vector3.UP)\n"
        "\n"
        "func _bounce_off(n: Vector3) -> Vector3:\n"
        "\treturn n.bounce(n)\n",
    )
    result = extract_gdscript(gd)
    labels = _labels(result)
    assert any("_ready" in l for l in labels)
    assert any("_aim" in l for l in labels)
    assert any("_bounce_off" in l for l in labels)


def test_call_edges_between_functions(tmp_path):
    gd = _write(
        tmp_path / "ai.gd",
        "func _ready() -> void:\n"
        "\t_aim()\n"
        "\n"
        "func _aim() -> void:\n"
        "\t_bounce_off()\n"
        "\n"
        "func _bounce_off() -> void:\n"
        "\tpass\n",
    )
    result = extract_gdscript(gd)
    call_targets = _targets(result, relation="calls")
    # _ready -> _aim, _aim -> _bounce_off resolve within the file.
    assert any("_aim" in t for t in call_targets)
    assert any("_bounce_off" in t for t in call_targets)


def test_inner_class_becomes_node(tmp_path):
    gd = _write(
        tmp_path / "container.gd",
        "extends Node\n"
        "\n"
        "class Inner:\n"
        "\tfunc helper() -> void:\n"
        "\t\tpass\n",
    )
    result = extract_gdscript(gd)
    assert "Inner" in _labels(result)


# ── parity extras: extends, class_name, signals, vars/@export, preload ───────

def test_extends_creates_inheritance_edge(tmp_path):
    gd = _write(tmp_path / "enemy.gd", "extends CharacterBody3D\n\nfunc _ready() -> void:\n\tpass\n")
    result = extract_gdscript(gd)
    base_ids = {n["id"] for n in result["nodes"] if n["label"] == "CharacterBody3D"}
    assert base_ids, "base type node not created"
    assert _targets(result, relation="inherits") & base_ids, "no inherits edge to base"


def test_class_name_recorded_on_file_node(tmp_path):
    gd = _write(tmp_path / "lead_aim.gd", "extends Node\nclass_name LeadAim\n")
    result = extract_gdscript(gd)
    file_node = next(n for n in result["nodes"] if n["label"] == "lead_aim.gd")
    assert file_node.get("gdscript_class_name") == "LeadAim"


def test_signal_becomes_node(tmp_path):
    gd = _write(tmp_path / "emitter.gd", "extends Node\nsignal target_acquired(who)\nsignal died\n")
    result = extract_gdscript(gd)
    labels = _labels(result)
    assert "target_acquired" in labels
    assert "died" in labels


def test_member_vars_and_export_flag(tmp_path):
    gd = _write(
        tmp_path / "tank.gd",
        "extends Node\n"
        "@export var speed: float = 5.0\n"
        "const MAX_HP := 3\n"
        "var _hp := 3\n"
        "\n"
        "func _ready() -> void:\n"
        "\tvar local_only := 1\n",
    )
    result = extract_gdscript(gd)
    labels = _labels(result)
    assert "speed" in labels
    assert "MAX_HP" in labels
    assert "_hp" in labels
    # function-local vars must NOT become member nodes (noise)
    assert "local_only" not in labels
    speed = next(n for n in result["nodes"] if n["label"] == "speed")
    assert speed.get("gdscript_exported") is True


def test_preload_creates_import_edge(tmp_path):
    _write(tmp_path / "project.godot", "[application]\n")
    _write(tmp_path / "scripts" / "util.gd", "extends Node\n")
    gd = _write(
        tmp_path / "scripts" / "main.gd",
        'extends Node\nconst Util = preload("res://scripts/util.gd")\n',
    )
    result = extract_gdscript(gd)
    assert _make_id(str(tmp_path / "scripts" / "util.gd")) in _targets(result, relation="imports")


def test_load_inside_function_creates_import_edge(tmp_path):
    _write(tmp_path / "project.godot", "[application]\n")
    _write(tmp_path / "data" / "cfg.tres", "")
    gd = _write(
        tmp_path / "main.gd",
        'extends Node\n\nfunc _ready() -> void:\n\tvar c = load("res://data/cfg.tres")\n',
    )
    result = extract_gdscript(gd)
    assert _make_id(str(tmp_path / "data" / "cfg.tres")) in _targets(result, relation="imports")
