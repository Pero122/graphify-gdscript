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
from graphify.extract import _make_id, extract, extract_gdscript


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


# ── v2: cross-file member-call resolution (autoload + class_name) ─────────────

def _calls(result: dict) -> set[tuple[str, str]]:
    return _edges(result, "calls")


def test_autoload_method_call_resolves_cross_file(tmp_path):
    # GameState is registered as an autoload singleton in project.godot; a call to
    # GameState.reset() in another file must resolve to reset() in game_state.gd.
    _write(
        tmp_path / "project.godot",
        '[application]\n\n[autoload]\n\nGameState="*res://game_state.gd"\n',
    )
    target = _write(
        tmp_path / "game_state.gd",
        "extends Node\nclass_name GameState\n\nfunc reset() -> void:\n\tpass\n",
    )
    caller = _write(
        tmp_path / "player.gd",
        "extends Node\n\nfunc _ready() -> void:\n\tGameState.reset()\n",
    )
    result = extract([target, caller], cache_root=tmp_path)
    reset_ids = {
        n["id"] for n in result["nodes"]
        if n.get("label") == "reset()" and str(n.get("source_file", "")).endswith("game_state.gd")
    }
    assert reset_ids, "reset() node missing"
    assert any(t in reset_ids for (_s, t) in _calls(result)), \
        "no cross-file call edge to GameState.reset()"


def test_class_name_method_call_resolves_cross_file(tmp_path):
    # A global class_name (no autoload) is also a script identity: LeadAim.compute()
    # must resolve to compute() in the file declaring `class_name LeadAim`.
    _write(tmp_path / "project.godot", "[application]\n")
    target = _write(
        tmp_path / "lead_aim.gd",
        "extends Node\nclass_name LeadAim\n\nfunc compute() -> int:\n\treturn 1\n",
    )
    caller = _write(
        tmp_path / "turret.gd",
        "extends Node\n\nfunc fire() -> void:\n\tLeadAim.compute()\n",
    )
    result = extract([target, caller], cache_root=tmp_path)
    compute_ids = {
        n["id"] for n in result["nodes"]
        if n.get("label") == "compute()" and str(n.get("source_file", "")).endswith("lead_aim.gd")
    }
    assert compute_ids, "compute() node missing"
    assert any(t in compute_ids for (_s, t) in _calls(result)), \
        "no cross-file call edge to LeadAim.compute()"


def test_ambiguous_class_name_receiver_not_resolved(tmp_path):
    # Two files both claim `class_name Dup` (a malformed corpus). The single-
    # definition god-node guard must bail rather than pick one arbitrarily.
    _write(tmp_path / "project.godot", "[application]\n")
    a = _write(tmp_path / "a.gd", "extends Node\nclass_name Dup\n\nfunc go() -> void:\n\tpass\n")
    b = _write(tmp_path / "b.gd", "extends Node\nclass_name Dup\n\nfunc go() -> void:\n\tpass\n")
    caller = _write(
        tmp_path / "caller.gd",
        "extends Node\n\nfunc run() -> void:\n\tDup.go()\n",
    )
    result = extract([a, b, caller], cache_root=tmp_path)
    go_ids = {n["id"] for n in result["nodes"] if n.get("label") == "go()"}
    assert not (go_ids & {t for (_s, t) in _calls(result)}), \
        "ambiguous Dup.go() should not resolve to either go()"


def test_lowercase_receiver_not_cross_file_resolved(tmp_path):
    # A lowercase receiver is an instance/local/builtin (`velocity.reset()`), not a
    # script identity — it must never resolve to a same-named top-level function in
    # another file, even when one exists.
    _write(tmp_path / "project.godot", "[application]\n")
    other = _write(tmp_path / "other.gd", "extends Node\n\nfunc reset() -> void:\n\tpass\n")
    caller = _write(
        tmp_path / "mover.gd",
        "extends Node\n\nvar velocity := Vector3.ZERO\n\nfunc step() -> void:\n\tvelocity.reset()\n",
    )
    result = extract([other, caller], cache_root=tmp_path)
    reset_ids = {
        n["id"] for n in result["nodes"]
        if n.get("label") == "reset()" and str(n.get("source_file", "")).endswith("other.gd")
    }
    assert reset_ids, "reset() node missing"
    assert not (reset_ids & {t for (_s, t) in _calls(result)}), \
        "lowercase velocity.reset() must not resolve cross-file"


# ── v3 Slice A: .tscn/.tres scene extraction ─────────────────────────────────

def test_tscn_tres_in_code_extensions():
    assert ".tscn" in CODE_EXTENSIONS
    assert ".tres" in CODE_EXTENSIONS


def test_tscn_ext_resource_script_creates_imports_from_edge(tmp_path):
    from graphify.extract import extract_tscn
    (tmp_path / "project.godot").write_text("config_version=5\n")
    (tmp_path / "player.gd").write_text("extends Node\n")
    scene = tmp_path / "player.tscn"
    scene.write_text(
        '[gd_scene load_steps=2 format=3]\n\n'
        '[ext_resource type="Script" path="res://player.gd" id="1_abc"]\n\n'
        '[node name="Player" type="Node"]\n'
    )
    result = extract_tscn(scene)
    targets = {e["target"] for e in result["edges"] if e["relation"] == "imports_from"}
    assert _make_id(str(tmp_path / "player.gd")) in targets


def test_tres_ext_resource_creates_imports_from_edge(tmp_path):
    from graphify.extract import extract_tres
    (tmp_path / "project.godot").write_text("config_version=5\n")
    (tmp_path / "stats.gd").write_text("extends Resource\n")
    res = tmp_path / "enemy.tres"
    res.write_text(
        '[gd_resource type="Resource" load_steps=2 format=3]\n\n'
        '[ext_resource type="Script" path="res://stats.gd" id="1_def"]\n\n'
        '[resource]\n'
    )
    result = extract_tres(res)
    targets = {e["target"] for e in result["edges"] if e["relation"] == "imports_from"}
    assert _make_id(str(tmp_path / "stats.gd")) in targets


def test_tscn_instance_creates_instances_edge(tmp_path):
    from graphify.extract import extract_tscn
    (tmp_path / "project.godot").write_text("config_version=5\n")
    (tmp_path / "bullet.tscn").write_text("[gd_scene format=3]\n")
    scene = tmp_path / "tank.tscn"
    scene.write_text(
        '[gd_scene load_steps=2 format=3]\n\n'
        '[ext_resource type="PackedScene" path="res://bullet.tscn" id="1_bul"]\n\n'
        '[node name="Tank" type="Node2D"]\n\n'
        '[node name="Bullet" parent="." instance=ExtResource("1_bul")]\n'
    )
    result = extract_tscn(scene)
    inst = {e["target"] for e in result["edges"] if e["relation"] == "instances"}
    assert _make_id(str(tmp_path / "bullet.tscn")) in inst


def test_tscn_connection_resolves_to_method_cross_file(tmp_path):
    # Resolve to avoid the macOS /var -> /private/var symlink mismatch, which would
    # otherwise break the import-evidence lookup (a tmpdir artifact, not real-corpus).
    tmp_path = tmp_path.resolve()
    (tmp_path / "project.godot").write_text("config_version=5\n")
    player = tmp_path / "player.gd"
    player.write_text("extends Node\n\nfunc _on_pressed():\n\tpass\n")
    scene = tmp_path / "ui.tscn"
    scene.write_text(
        '[gd_scene load_steps=2 format=3]\n\n'
        '[ext_resource type="Script" path="res://player.gd" id="1_p"]\n\n'
        '[node name="UI" type="Control"]\n'
        'script = ExtResource("1_p")\n\n'
        '[node name="Btn" type="Button" parent="."]\n\n'
        '[connection signal="pressed" from="Btn" to="UI" method="_on_pressed"]\n'
    )
    result = extract([player, scene], cache_root=tmp_path)
    # Find the resolved func node by label+source (ids get relativized in extract()).
    func_ids = {
        n["id"] for n in result["nodes"]
        if n.get("label") == "_on_pressed()"
        and str(n.get("source_file", "")).endswith("player.gd")
    }
    assert func_ids, "_on_pressed() node missing"
    calls = [e for e in result["edges"]
             if e["relation"] == "calls" and e["target"] in func_ids]
    assert calls, "connection method did not resolve to player.gd::_on_pressed()"
    # The calls edge source must be a real node id (not a stale/dangling id).
    node_ids = {n["id"] for n in result["nodes"]}
    assert all(e["source"] in node_ids for e in calls), "calls edge source is dangling"
    # imports_from supplies module evidence -> the call is promoted to EXTRACTED.
    assert any(e.get("confidence") == "EXTRACTED" for e in calls)


def test_tscn_connection_disambiguates_via_imports_from(tmp_path):
    """The load-bearing imports_from decision: when the connection method name is
    defined in TWO files but the scene only imports ONE, module evidence must
    resolve the call to the imported file's method (not the other)."""
    tmp_path = tmp_path.resolve()
    (tmp_path / "project.godot").write_text("config_version=5\n")
    (tmp_path / "a.gd").write_text("extends Node\n\nfunc _on_hit():\n\tpass\n")
    (tmp_path / "b.gd").write_text("extends Node\n\nfunc _on_hit():\n\tpass\n")
    scene = tmp_path / "s.tscn"
    scene.write_text(
        '[gd_scene load_steps=2 format=3]\n\n'
        '[ext_resource type="Script" path="res://a.gd" id="1_a"]\n\n'
        '[node name="S" type="Node"]\nscript = ExtResource("1_a")\n\n'
        '[connection signal="hit" from="S" to="." method="_on_hit"]\n'
    )
    result = extract([tmp_path / "a.gd", tmp_path / "b.gd", scene], cache_root=tmp_path)
    id_to_file = {n["id"]: str(n.get("source_file", "")) for n in result["nodes"]}
    targets = [id_to_file.get(e["target"], "") for e in result["edges"]
               if e["relation"] == "calls"]
    assert any(t.endswith("a.gd") for t in targets), "did not resolve to imported a.gd"
    assert not any(t.endswith("b.gd") for t in targets), "wrongly resolved to b.gd"


# ── v3 Slice B: signal emit/connect flow edges ───────────────────────────────

def test_signal_emit_creates_emits_edge(tmp_path):
    from graphify.extract import _file_stem
    gd = tmp_path / "enemy.gd"
    gd.write_text("extends Node\n\nsignal died\n\nfunc die():\n\tdied.emit()\n")
    result = extract_gdscript(gd)
    signal_nid = _make_id(str(gd), "signal", "died")
    func_nid = _make_id(_file_stem(gd), "die")
    emits = [e for e in result["edges"]
             if e["relation"] == "emits" and e["source"] == func_nid
             and e["target"] == signal_nid]
    assert emits, "die() -> died emits edge missing"


def test_signal_connect_creates_connected_to_edge(tmp_path):
    from graphify.extract import _file_stem
    gd = tmp_path / "boss.gd"
    gd.write_text(
        "extends Node\n\nsignal died\n\n"
        "func _ready():\n\tdied.connect(_on_died)\n\n"
        "func _on_died():\n\tpass\n"
    )
    result = extract_gdscript(gd)
    signal_nid = _make_id(str(gd), "signal", "died")
    cb_nid = _make_id(_file_stem(gd), "_on_died")
    conn = [e for e in result["edges"]
            if e["relation"] == "connected_to" and e["source"] == signal_nid
            and e["target"] == cb_nid]
    assert conn, "died -> _on_died connected_to edge missing"


def test_emit_on_undeclared_signal_no_dangling_edge(tmp_path):
    gd = tmp_path / "user.gd"
    # EventBus.changed is an autoload signal — NOT locally declared here.
    gd.write_text("extends Node\n\nfunc go():\n\tEventBus.changed.emit()\n")
    result = extract_gdscript(gd)
    assert not [e for e in result["edges"] if e["relation"] == "emits"]
    # Every emit/connect edge endpoint must be a known node (no dangling).
    node_ids = {n["id"] for n in result["nodes"]}
    for e in result["edges"]:
        if e["relation"] in ("emits", "connected_to"):
            assert e["source"] in node_ids and e["target"] in node_ids


def test_same_stem_scene_and_script_do_not_collide(tmp_path):
    """tank.gd and tank.tscn (same dir+stem) must not collapse to one node id,
    or the scene->script imports_from / instances edges dangle (idiomatic Godot)."""
    tmp_path = tmp_path.resolve()
    (tmp_path / "project.godot").write_text("config_version=5\n")
    d = tmp_path / "tank"
    d.mkdir()
    (d / "tank.gd").write_text("extends Node\n\nfunc _ready():\n\tpass\n")
    (d / "tank.tscn").write_text(
        '[gd_scene load_steps=2 format=3]\n\n'
        '[ext_resource type="Script" path="res://tank/tank.gd" id="1_s"]\n\n'
        '[node name="Tank" type="Node"]\nscript = ExtResource("1_s")\n'
    )
    enemy = tmp_path / "enemy.tscn"
    enemy.write_text(
        '[gd_scene load_steps=2 format=3]\n\n'
        '[ext_resource type="PackedScene" path="res://tank/tank.tscn" id="1_t"]\n\n'
        '[node name="Enemy" type="Node"]\n\n'
        '[node name="T" parent="." instance=ExtResource("1_t")]\n'
    )
    result = extract([d / "tank.gd", d / "tank.tscn", enemy], cache_root=tmp_path)
    node_ids = {n["id"] for n in result["nodes"]}
    impf = [e for e in result["edges"] if e["relation"] == "imports_from"]
    inst = [e for e in result["edges"] if e["relation"] == "instances"]
    assert impf and all(e["target"] in node_ids for e in impf), "imports_from target dangles"
    assert inst and all(e["target"] in node_ids for e in inst), "instances target dangles"
