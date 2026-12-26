from __future__ import annotations

import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

import pytest

PLUGIN_ROOT = Path(__file__).resolve().parent.parent
SKILL_ROOT = PLUGIN_ROOT / "skills" / "tech-video-production"
SCRIPTS_DIR = SKILL_ROOT / "scripts"
STARTER_DIR = SKILL_ROOT / "assets" / "remotion-starter"
STAGE_GATE_PY = SCRIPTS_DIR / "stage_gate.py"
VIDEO_PIPELINE_PY = SCRIPTS_DIR / "video_pipeline.py"
SCHEMA_JSON_PATH = PLUGIN_ROOT / "schema" / "style_dimensions.json"
STYLE_STORE_PY = PLUGIN_ROOT / "mcp" / "style_store.py"
STYLE_STUDIO_SERVER_PY = PLUGIN_ROOT / "mcp" / "style_studio_server.py"
MCP_HTML_PATH = PLUGIN_ROOT / "mcp" / "style_studio_app.html"
DUPLICATE_HTML_PATH = SKILL_ROOT / "assets" / "style-studio.html"
REMOTION_NODE_REF = (
    Path(os.environ["REMOTION_NODE_REF"])
    if os.environ.get("REMOTION_NODE_REF")
    else STARTER_DIR
)


def _resolve_tsc_bin() -> Path | None:
    candidate = REMOTION_NODE_REF / "node_modules" / ".bin" / "tsc"
    if candidate.is_file():
        return candidate
    found = shutil.which("tsc")
    return Path(found) if found else None


def _resolve_remotion_node_ref() -> Path | None:
    if (REMOTION_NODE_REF / "node_modules").is_dir():
        return REMOTION_NODE_REF
    tsc_bin = _resolve_tsc_bin()
    if tsc_bin is not None:
        # e.g. <ref>/node_modules/.bin/tsc -> <ref>
        maybe_nm = tsc_bin.parent.parent
        if maybe_nm.name == "node_modules" and maybe_nm.is_dir():
            return maybe_nm.parent
    return None

VALID_13_DIMS = {
    "canvas": "blueprint-navy",
    "accent": "chalk-cyan",
    "backdrop": "grid",
    "typography": "mono-tech",
    "surface": "glass",
    "hud": "minimal",
    "subtitle": "none",
    "density": "balanced",
    "diagramLine": "ortho-solid",
    "chartStyle": "tufte-minimal",
    "chartPalette": "diverging",
    "motion": "cinematic",
    "audioMood": "bgm-duck-sfx",
}


def _load_module(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, str(path))
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _base_storyboard(**extra) -> dict:
    sb = {
        "title": "Test Course",
        "fps": 30,
        "width": 1920,
        "height": 1080,
        "chapters": [{"id": "ch1", "index": 1, "title": "Intro", "color": "#3B82F6"}],
        "shots": [
            {
                "id": "shot-01",
                "index": 1,
                "chapterId": "ch1",
                "title": "Opening",
                "template": "title-hero",
                "templateProps": {
                    "headline": "Hello",
                    "subtitle": "World",
                },
                "segments": [{"text": "欢迎来到本期技术科普课程。"}],
            }
        ],
    }
    sb.update(extra)
    return sb


def test_storyboard_accepts_valid_13dim_style_dimensions(tmp_path: Path) -> None:
    sb_path = tmp_path / "storyboard.json"
    out_path = tmp_path / "report.json"
    sb_path.write_text(
        json.dumps(
            _base_storyboard(
                theme="dark-tech",
                styleProfile="blueprint-custom",
                styleDimensions=VALID_13_DIMS,
            ),
            ensure_ascii=False,
        ),
        "utf-8",
    )

    proc = subprocess.run(
        [sys.executable, str(STAGE_GATE_PY), "storyboard", "--input", str(sb_path), "--output", str(out_path)],
        capture_output=True,
        text=True,
    )
    assert proc.returncode == 0, f"stdout={proc.stdout}\nstderr={proc.stderr}"
    report = json.loads(out_path.read_text("utf-8"))
    assert report["passed"] is True
    assert report["errorCount"] == 0


def test_storyboard_rejects_invalid_style_dimensions(tmp_path: Path) -> None:
    # 1. Invalid key & invalid value
    sb_path = tmp_path / "storyboard_bad.json"
    out_path = tmp_path / "report_bad.json"
    sb_path.write_text(
        json.dumps(
            _base_storyboard(
                styleDimensions={
                    "canvas": "not-a-canvas",
                    "unknownAxis": "foo",
                    "audioMood": "invalid-mood",
                }
            ),
            ensure_ascii=False,
        ),
        "utf-8",
    )

    proc = subprocess.run(
        [sys.executable, str(STAGE_GATE_PY), "storyboard", "--input", str(sb_path), "--output", str(out_path)],
        capture_output=True,
        text=True,
    )
    assert proc.returncode == 1
    report = json.loads(out_path.read_text("utf-8"))
    assert report["passed"] is False
    issues = {(e["scope"], e["issue"]) for e in report["errors"]}
    assert ("styleDimensions.canvas", "unknown_style_dimension_value") in issues
    assert ("styleDimensions.unknownAxis", "unknown_style_dimension_key") in issues
    assert ("styleDimensions.audioMood", "unknown_style_dimension_value") in issues

    # 2. Non-dict styleDimensions
    sb_path2 = tmp_path / "storyboard_nondict.json"
    out_path2 = tmp_path / "report_nondict.json"
    sb_path2.write_text(
        json.dumps(_base_storyboard(styleDimensions=["canvas"]), ensure_ascii=False),
        "utf-8",
    )
    proc2 = subprocess.run(
        [sys.executable, str(STAGE_GATE_PY), "storyboard", "--input", str(sb_path2), "--output", str(out_path2)],
        capture_output=True,
        text=True,
    )
    assert proc2.returncode == 1
    report2 = json.loads(out_path2.read_text("utf-8"))
    assert any(e["issue"] == "invalid_style_dimensions" for e in report2["errors"])


def test_storyboard_preserves_legacy_theme_and_10dim_style(tmp_path: Path) -> None:
    sb_path = tmp_path / "storyboard_legacy.json"
    out_path = tmp_path / "report_legacy.json"
    sb_path.write_text(
        json.dumps(
            _base_storyboard(
                theme="chalkboard",
                style={
                    "hud": "minimal",
                    "subtitle": "cinema",
                    "surface": "borderless",
                    "typography": "editorial",
                    "motion": "smooth",
                    "background": "solid",
                    "accent": "cool",
                    "density": "airy",
                    "transition": "fade",
                    "chartStyle": "curved",
                },
            ),
            ensure_ascii=False,
        ),
        "utf-8",
    )

    proc = subprocess.run(
        [sys.executable, str(STAGE_GATE_PY), "storyboard", "--input", str(sb_path), "--output", str(out_path)],
        capture_output=True,
        text=True,
    )
    assert proc.returncode == 0, f"stdout={proc.stdout}\nstderr={proc.stderr}"
    report = json.loads(out_path.read_text("utf-8"))
    assert report["passed"] is True


def test_init_with_style_profile_writes_profile_and_dimensions(tmp_path: Path) -> None:
    profile_path = tmp_path / "my-blueprint.json"
    profile_path.write_text(
        json.dumps(
            {
                "schemaVersion": "2.0",
                "name": "my-blueprint",
                "dimensions": VALID_13_DIMS,
            },
            ensure_ascii=False,
        ),
        "utf-8",
    )
    proj_dir = tmp_path / "demo-project"
    proc = subprocess.run(
        [
            sys.executable,
            str(STAGE_GATE_PY),
            "init",
            "--project-dir",
            str(proj_dir),
            "--title",
            "Blueprint Demo",
            "--style-profile",
            str(profile_path),
        ],
        capture_output=True,
        text=True,
    )
    assert proc.returncode == 0, f"stdout={proc.stdout}\nstderr={proc.stderr}"
    sb = json.loads((proj_dir / "src" / "data" / "storyboard.json").read_text("utf-8"))
    assert sb["styleProfile"] == "my-blueprint"
    assert sb["styleDimensions"] == VALID_13_DIMS


def test_studio_single_html_source_and_skips_active_style(tmp_path: Path) -> None:
    # CR-12: single source of truth HTML & duplicate removed
    assert MCP_HTML_PATH.is_file(), f"Missing canonical MCP HTML: {MCP_HTML_PATH}"
    assert not DUPLICATE_HTML_PATH.exists(), f"Duplicate HTML still exists: {DUPLICATE_HTML_PATH}"

    sg = _load_module("stage_gate_test_mod", STAGE_GATE_PY)
    assert sg.STYLE_STUDIO_HTML.resolve() == MCP_HTML_PATH.resolve()

    # CR-11: GET /api/styles skips active_style.json and invalid entries
    styles_dir = tmp_path / "styles"
    styles_dir.mkdir()
    (styles_dir / "active_style.json").write_text(
        json.dumps({"name": "active-should-skip", "dimensions": VALID_13_DIMS}),
        "utf-8",
    )
    (styles_dir / "valid-style.json").write_text(
        json.dumps({"schemaVersion": "2.0", "name": "valid-style", "dimensions": VALID_13_DIMS}),
        "utf-8",
    )
    (styles_dir / "broken.json").write_text("{not valid json", "utf-8")
    (styles_dir / "missing-dims.json").write_text(json.dumps({"name": "no-dims"}), "utf-8")
    (styles_dir / "list.json").write_text(json.dumps(["a", "b"]), "utf-8")

    proc = subprocess.Popen(
        [
            sys.executable,
            str(STAGE_GATE_PY),
            "studio",
            "--port",
            "0",
            "--no-open",
            "--styles-dir",
            str(styles_dir),
        ],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        assert proc.stdout is not None
        line = proc.stdout.readline()
        m = re.search(r"http://127\.0\.0\.1:(\d+)/", line)
        assert m is not None, f"Failed to parse studio port from: {line!r}"
        port = int(m.group(1))

        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/styles", timeout=5) as resp:
            assert resp.status == 200
            data = json.loads(resp.read().decode("utf-8"))
        names = [s["name"] for s in data["styles"]]
        assert names == ["valid-style"]

        with urllib.request.urlopen(f"http://127.0.0.1:{port}/", timeout=5) as html_resp:
            assert html_resp.status == 200
            body = html_resp.read().decode("utf-8")
            assert "<html" in body.lower()
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()


def test_video_pipeline_style_dimensions_and_audio_mood(monkeypatch: pytest.MonkeyPatch) -> None:
    import types

    # Stub voiceover_master & numpy if missing so video_pipeline imports cleanly in minimal envs
    if "voiceover_master" not in sys.modules:
        monkeypatch.setitem(sys.modules, "voiceover_master", types.ModuleType("voiceover_master"))
    if "numpy" not in sys.modules:
        monkeypatch.setitem(sys.modules, "numpy", types.ModuleType("numpy"))

    vp = _load_module("video_pipeline_test_mod", VIDEO_PIPELINE_PY)

    # Behavioral assertions: resolve_chapter_sfx honors audioMood and explicit override
    assert vp.resolve_chapter_sfx(None, {"audioMood": "bgm-duck-sfx"}) == "chime"
    assert vp.resolve_chapter_sfx(None, {"audioMood": "bgm-duck"}) is None
    assert vp.resolve_chapter_sfx(None, {"audioMood": "pure-voice"}) is None
    assert vp.resolve_chapter_sfx(None, None) is None
    assert vp.resolve_chapter_sfx("/custom/sfx.wav", {"audioMood": "bgm-duck-sfx"}) == "/custom/sfx.wav"

    # Behavioral assertion: _build_timeline_output persists styleProfile, styleDimensions, and chapters
    tl = vp._build_timeline_output(
        board={"title": "Demo"},
        fps=30,
        width=1920,
        height=1080,
        theme_name="dark-tech",
        style_cfg=None,
        style_profile="3b1b-theater",
        style_dims=VALID_13_DIMS,
        chapters_meta=[{"id": "ch1", "title": "Ch1", "color": "#38bdf8"}],
        audio_meta={"totalFrames": 90, "totalDurationSec": 3.0},
        shots_out=[{"id": "s01", "durationInFrames": 90}],
    )
    assert tl["styleProfile"] == "3b1b-theater"
    assert tl["styleDimensions"] == VALID_13_DIMS
    assert tl["chapters"] == [{"id": "ch1", "title": "Ch1", "color": "#38bdf8"}]
    assert tl["shots"][0]["id"] == "s01"


def _parse_html_all_dims(html_text: str) -> dict[str, set[str]]:
    def _extract_obj_keys(const_name: str) -> set[str]:
        m = re.search(rf"const\s+{const_name}\s*=\s*\{{(.*?)\n\s*\}};", html_text, re.S)
        assert m is not None, f"Could not find const {const_name} in style_studio_app.html"
        keys = set()
        for line in m.group(1).splitlines():
            km = re.match(r"\s*(?:'([^']+)'|\"([^\"]+)\"|([A-Za-z_][A-Za-z0-9_-]*))\s*:\s*\{", line)
            if km:
                keys.add(km.group(1) or km.group(2) or km.group(3))
        return keys

    canvases_keys = _extract_obj_keys("CANVASES")
    accents_keys = _extract_obj_keys("ACCENTS")

    m = re.search(r"const\s+ALL_DIMS\s*=\s*\{(.*?)\n\s*\};", html_text, re.S)
    assert m is not None, "Could not find const ALL_DIMS in style_studio_app.html"
    dims: dict[str, set[str]] = {}
    for line in m.group(1).splitlines():
        dm = re.match(r"\s*([A-Za-z_][A-Za-z0-9_]*)\s*:\s*\{.*options\s*:\s*(.*)\}\s*,?\s*$", line)
        if not dm:
            continue
        key, opts_expr = dm.group(1), dm.group(2)
        if "Object.entries(CANVASES)" in opts_expr:
            dims[key] = canvases_keys
        elif "Object.entries(ACCENTS)" in opts_expr:
            dims[key] = accents_keys
        else:
            vals = set(re.findall(r"\[\s*'([^']+)'\s*,", opts_expr))
            dims[key] = vals
    return dims


def _parse_ts_style_dimensions(ts_text: str) -> dict[str, set[str]]:
    type_aliases: dict[str, set[str]] = {}
    for m in re.finditer(r"export\s+type\s+([A-Za-z0-9_]+)\s*=\s*([^;]+);", ts_text, re.S):
        alias_name = m.group(1)
        literals = set(re.findall(r"'([^']+)'", m.group(2)))
        if literals:
            type_aliases[alias_name] = literals

    iface_m = re.search(r"export\s+interface\s+StyleDimensions\s*\{(.*?)\}", ts_text, re.S)
    assert iface_m is not None, "Could not find export interface StyleDimensions in types.ts"
    dims: dict[str, set[str]] = {}
    for line in iface_m.group(1).splitlines():
        fm = re.match(r"\s*([A-Za-z0-9_]+)\??\s*:\s*([A-Za-z0-9_]+)\s*;", line)
        if fm:
            field_name, type_name = fm.group(1), fm.group(2)
            assert type_name in type_aliases, f"Unknown TS type alias {type_name} for {field_name}"
            dims[field_name] = type_aliases[type_name]
    return dims


def test_four_file_13dim_schema_consistency() -> None:
    mcp_mod = _load_module("style_studio_server_schema_mod", STYLE_STUDIO_SERVER_PY)
    sg_mod = _load_module("stage_gate_schema_mod", STAGE_GATE_PY)

    server_dims = {k: set(v) for k, v in mcp_mod.VALID_DIMENSIONS.items()}
    gate_dims = {k: set(v) for k, v in sg_mod.ALLOWED_STYLE_DIMENSIONS.items()}
    html_dims = _parse_html_all_dims(MCP_HTML_PATH.read_text("utf-8"))
    ts_dims = _parse_ts_style_dimensions((STARTER_DIR / "src" / "types.ts").read_text("utf-8"))

    assert len(server_dims) == 13
    assert set(server_dims.keys()) == set(gate_dims.keys()) == set(html_dims.keys()) == set(ts_dims.keys())
    for key in sorted(server_dims.keys()):
        assert server_dims[key] == gate_dims[key], f"Mismatch server vs stage_gate for {key}"
        assert server_dims[key] == html_dims[key], f"Mismatch server vs HTML ALL_DIMS for {key}"
        assert server_dims[key] == ts_dims[key], f"Mismatch server vs types.ts for {key}"


def test_four_end_schema_and_diverging_palette_consistency() -> None:
    """Verify 13-dimension enums and 6-color diverging palette match across schema, style_store, HTML, and theme.ts."""
    schema = json.loads(SCHEMA_JSON_PATH.read_text("utf-8"))
    store_mod = _load_module("style_store_schema_mod", STYLE_STORE_PY)
    html_text = MCP_HTML_PATH.read_text("utf-8")
    theme_text = (STARTER_DIR / "src" / "theme.ts").read_text("utf-8")
    types_text = (STARTER_DIR / "src" / "types.ts").read_text("utf-8")

    schema_dims = {k: set(v) for k, v in schema["validDimensions"].items()}
    store_dims = {k: set(v) for k, v in store_mod.VALID_DIMENSIONS.items()}
    html_dims = _parse_html_all_dims(html_text)
    ts_dims = _parse_ts_style_dimensions(types_text)

    assert len(schema_dims) == 13
    assert set(schema_dims.keys()) == set(store_dims.keys()) == set(html_dims.keys()) == set(ts_dims.keys())
    for key in sorted(schema_dims.keys()):
        assert schema_dims[key] == store_dims[key], f"schema vs style_store mismatch for {key}"
        assert schema_dims[key] == html_dims[key], f"schema vs style_studio_app.html mismatch for {key}"
        assert schema_dims[key] == ts_dims[key], f"schema vs remotion-starter/src/types.ts mismatch for {key}"

    schema_div = [c.upper() for c in schema["chartPalettes"]["diverging"]]
    store_div = [c.upper() for c in store_mod.CHART_PALETTES["diverging"]]
    fallback_div = [c.upper() for c in store_mod._FALLBACK_CHART_PALETTES["diverging"]]

    html_div_m = re.search(r"const\s+DIVERGING_PALETTE\s*=\s*\[([^\]]+)\]", html_text)
    assert html_div_m is not None, "DIVERGING_PALETTE not found in style_studio_app.html"
    html_div = [c.upper() for c in re.findall(r"'(#[0-9A-Fa-f]{6})'", html_div_m.group(1))]

    theme_div_m = re.search(
        r"chartPalette\s*===\s*'diverging'\)\s*\{\s*seriesColors\s*=\s*\[([^\]]+)\]",
        theme_text,
        re.S,
    )
    assert theme_div_m is not None, "diverging seriesColors not found in theme.ts"
    theme_div = [c.upper() for c in re.findall(r"'(#[0-9A-Fa-f]{6})'", theme_div_m.group(1))]

    assert len(schema_div) == 6
    assert schema_div == store_div == fallback_div == html_div == theme_div


def test_resolve_theme_runtime_contract(tmp_path: Path) -> None:
    tsc_bin = _resolve_tsc_bin()
    if tsc_bin is None:
        pytest.skip(f"tsc not found in {REMOTION_NODE_REF} or PATH; set REMOTION_NODE_REF or install typescript")

    dist_dir = tmp_path / "dist"
    node_ref = _resolve_remotion_node_ref()
    env = os.environ.copy()
    path_prefix = f"{node_ref / 'bin'}:" if node_ref and (node_ref / "bin").is_dir() else ""
    env["PATH"] = f"{path_prefix}/opt/homebrew/bin:/usr/local/bin:{env.get('PATH', '')}"

    compile_proc = subprocess.run(
        [
            str(tsc_bin),
            str(STARTER_DIR / "src" / "theme.ts"),
            "--module",
            "commonjs",
            "--target",
            "ES2020",
            "--esModuleInterop",
            "--skipLibCheck",
            "--outDir",
            str(dist_dir),
        ],
        env=env,
        capture_output=True,
        text=True,
    )
    assert compile_proc.returncode == 0, f"tsc compile failed:\n{compile_proc.stdout}\n{compile_proc.stderr}"

    node_script = f"""
const assert = require('assert');
const {{ resolveTheme }} = require({json.dumps(str(dist_dir / 'theme.js'))});

// 1. motion -> derived transition & springConfig
const tCin = resolveTheme('dark-tech', undefined, {{ motion: 'cinematic' }});
assert.strictEqual(tCin.style.transition, 'fade');
assert.deepStrictEqual(tCin.springConfig, {{ damping: 18, stiffness: 95, mass: 0.9 }});

const tSnap = resolveTheme('dark-tech', undefined, {{ motion: 'snappy' }});
assert.strictEqual(tSnap.style.transition, 'slide');
assert.deepStrictEqual(tSnap.springConfig, {{ damping: 20, stiffness: 210, mass: 0.6 }});

const tRest = resolveTheme('dark-tech', undefined, {{ motion: 'restrained' }});
assert.strictEqual(tRest.style.transition, 'cut');
assert.deepStrictEqual(tRest.springConfig, {{ damping: 30, stiffness: 260, mass: 0.5 }});

// Explicit styleOverrides.transition takes precedence over motion-derived default
const tExplicit = resolveTheme('dark-tech', {{ transition: 'cut' }}, {{ motion: 'cinematic' }});
assert.strictEqual(tExplicit.style.transition, 'cut');

// 2. accent -> accentPrimaryOverride
const tRed = resolveTheme('dark-tech', undefined, {{ accent: 'editorial-red' }});
assert.strictEqual(tRed.accentPrimaryOverride, '#E11D48');
const tGreen = resolveTheme('dark-tech', undefined, {{ accent: 'terminal-green' }});
assert.strictEqual(tGreen.accentPrimaryOverride, '#10B981');
const tMonoDark = resolveTheme('dark-tech', undefined, {{ accent: 'monochrome' }});
assert.strictEqual(tMonoDark.accentPrimaryOverride, '#E4E4E7');
const tMonoLight = resolveTheme('light-paper', undefined, {{ accent: 'monochrome' }});
assert.strictEqual(tMonoLight.accentPrimaryOverride, '#18181B');

// 3. density -> stagePadX & densityGap
const tAiry = resolveTheme('dark-tech', undefined, {{ density: 'airy' }});
const tCompact = resolveTheme('dark-tech', undefined, {{ density: 'compact' }});
assert.strictEqual(tAiry.stagePadX, 104);
assert.strictEqual(tAiry.densityGap, 24);
assert.strictEqual(tCompact.stagePadX, 52);
assert.strictEqual(tCompact.densityGap, 12);

// 4. surface -> decarded / cardRadius / cardBorderWidth
const tBorderless = resolveTheme('dark-tech', undefined, {{ surface: 'borderless' }});
assert.strictEqual(tBorderless.decarded, true);
assert.strictEqual(tBorderless.cardRadius, 0);
const tBrutalist = resolveTheme('dark-tech', undefined, {{ surface: 'brutalist' }});
assert.strictEqual(tBrutalist.decarded, false);
assert.strictEqual(tBrutalist.cardRadius, 2);
assert.strictEqual(tBrutalist.cardBorderWidth, 2);

// 5. diagramLine
const tOrtho = resolveTheme('dark-tech', undefined, {{ diagramLine: 'ortho-solid' }});
assert.strictEqual(tOrtho.diagramLine, 'ortho-solid');
const tMin = resolveTheme('dark-tech', undefined, {{ diagramLine: 'minimal-thin' }});
assert.strictEqual(tMin.diagramLine, 'minimal-thin');
const tBez = resolveTheme('dark-tech', undefined, {{ diagramLine: 'bezier-glow' }});
assert.strictEqual(tBez.diagramLine, 'bezier-glow');

// 6. All 13 dimensions together
const tAll = resolveTheme('dark-tech', undefined, {json.dumps(VALID_13_DIMS)});
assert.strictEqual(tAll.bgDeep, '#0A192F');
assert.strictEqual(tAll.accentPrimaryOverride, '#58C4DD');
assert.strictEqual(tAll.showCoordGrid, true);
assert.strictEqual(tAll.hideSubtitle, true);
assert.strictEqual(tAll.style.hud, 'minimal');
assert.strictEqual(tAll.style.typography, 'mono-tech');
assert.strictEqual(tAll.style.chartStyle, 'minimal');
assert.strictEqual(tAll.style.transition, 'fade');
console.log('OK');
"""
    run_proc = subprocess.run(["node", "-e", node_script], env=env, capture_output=True, text=True)
    assert run_proc.returncode == 0, f"node runtime contract failed:\nSTDOUT:\n{run_proc.stdout}\nSTDERR:\n{run_proc.stderr}"
    assert "OK" in run_proc.stdout


def test_remotion_templates_and_hud_13dim_consumption() -> None:
    templates_dir = STARTER_DIR / "src" / "templates"
    tpl_files = sorted(templates_dir.glob("*.tsx"))
    assert len(tpl_files) >= 4, "Expected TemplateRegistry split into modular <500-line template files"
    for tf in tpl_files:
        line_count = len(tf.read_text("utf-8").splitlines())
        assert line_count <= 500, f"Template file {tf.name} exceeds 500 lines ({line_count})"

    combined_tpl_src = "\n".join(tf.read_text("utf-8") for tf in tpl_files)
    hud_src = (STARTER_DIR / "src" / "components" / "ShellHUD.tsx").read_text("utf-8")

    # 1. Zero beatReveal(...) calls missing palette 5th arg across all template files
    call_matches = re.findall(r"beatReveal\(([^)]+)\)", combined_tpl_src)
    invocations = [args for args in call_matches if "number" not in args]
    assert len(invocations) >= 6, f"Expected at least 6 beatReveal invocations, got {len(invocations)}"
    for args in invocations:
        parts = [p.strip() for p in args.split(",")]
        assert len(parts) == 5 and parts[4] == "palette", f"beatReveal call missing palette: beatReveal({args})"

    # 2. All 9 templates use stageStyleFor(palette)
    assert combined_tpl_src.count("stageStyleFor(palette)") >= 9
    assert "CHART_SERIES_COLORS" not in combined_tpl_src

    # 3. Accent comes from palette.accentPrimaryOverride ?? chapter.color across templates and ShellHUD
    cleaned_tpl = combined_tpl_src.replace("palette.accentPrimaryOverride ?? chapter.color", "")
    assert "chapter.color" not in cleaned_tpl, "Templates still hardcode chapter.color instead of accent"
    cleaned_hud = hud_src.replace("palette.accentPrimaryOverride ?? chapter.color", "")
    assert "chapter.color" not in cleaned_hud, "ShellHUD still hardcodes chapter.color instead of accentColor"
    assert "palette.decarded" in hud_src


def test_remotion_starter_tsc_no_emit(tmp_path: Path) -> None:
    node_ref = _resolve_remotion_node_ref()
    tsc_bin = _resolve_tsc_bin()
    if node_ref is None or tsc_bin is None:
        pytest.skip(f"Reference node_modules/tsc not found at {REMOTION_NODE_REF} or PATH")

    proj = tmp_path / "remotion-starter"
    shutil.copytree(STARTER_DIR, proj, ignore=shutil.ignore_patterns("node_modules"))
    os.symlink(node_ref / "node_modules", proj / "node_modules")
    if (node_ref / "bin").is_dir():
        os.symlink(node_ref / "bin", proj / "bin")

    # Add a strict TypeScript contract check file that exercises all 13 StyleDimensions fields
    # and verifies resolveTheme/getTheme/ShotStreamContext/TemplateComponentProps signatures.
    contract_ts = proj / "src" / "_style_contract_check.ts"
    contract_ts.write_text(
        """
import {getTheme, resolveTheme} from './theme';
import {ShotStreamContext, StyleDimensions} from './types';
import {TemplateComponentProps} from './templates/TemplateRegistry';

const dims: StyleDimensions = {
  canvas: 'blueprint-navy',
  accent: 'chalk-cyan',
  backdrop: 'grid',
  typography: 'mono-tech',
  surface: 'glass',
  hud: 'minimal',
  subtitle: 'none',
  density: 'balanced',
  diagramLine: 'ortho-solid',
  chartStyle: 'tufte-minimal',
  chartPalette: 'diverging',
  motion: 'cinematic',
  audioMood: 'bgm-duck-sfx',
};

const resolved = resolveTheme('dark-tech', undefined, dims);
const resolved2 = getTheme('dark-tech', undefined, dims);
const _checkBool: boolean = resolved.showCoordGrid && resolved.hideSubtitle && resolved2.showGrid;
const _ctx: ShotStreamContext = {
  fps: 30,
  totalShots: 1,
  theme: 'dark-tech',
  styleDimensions: dims,
  chaptersMeta: [],
  shotPosInChapter: 0,
};
type _TplHasDims = TemplateComponentProps['styleDimensions'];
const _dimsRef: _TplHasDims = dims;
void _checkBool;
void _ctx;
void _dimsRef;
""",
        "utf-8",
    )

    env = os.environ.copy()
    env["PATH"] = f"{proj / 'bin'}:/opt/homebrew/bin:/usr/local/bin:{env.get('PATH', '')}"
    tsc_bin = proj / "node_modules" / ".bin" / "tsc"
    proc = subprocess.run([str(tsc_bin), "--noEmit"], cwd=str(proj), env=env, capture_output=True, text=True)
    assert proc.returncode == 0, f"tsc failed:\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"
