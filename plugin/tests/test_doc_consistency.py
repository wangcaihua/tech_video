"""Automated documentation consistency guardrails across agents/, skills/, and references/."""

from __future__ import annotations

from pathlib import Path

PLUGIN_ROOT = Path(__file__).resolve().parent.parent
REPO_ROOT = PLUGIN_ROOT.parent


def _all_doc_files() -> list[Path]:
    files: list[Path] = []
    for sub in ("agents", "skills"):
        root = PLUGIN_ROOT / sub
        if root.is_dir():
            files.extend(
                p for p in sorted(root.rglob("*.md")) if "node_modules" not in p.parts
            )
    return files


def _all_repo_doc_files() -> list[Path]:
    files = list(_all_doc_files())
    readme = REPO_ROOT / "README.md"
    if readme.is_file():
        files.append(readme)
    docs_dir = REPO_ROOT / "docs"
    if docs_dir.is_dir():
        files.extend(sorted(docs_dir.rglob("*.md")))
    return files


def test_no_stale_counts_or_legacy_lock_paths_in_docs() -> None:
    forbidden = [
        ("12-dimension", "Use 13-dimension style terminology"),
        ("7 templates", "TemplateRegistry has 9 templates"),
        ("7 reusable templates", "TemplateRegistry has 9 reusable templates"),
        ("all 7 templates", "TemplateRegistry has 9 templates"),
        ("3 themes", "ShellHUD supports 6 themes + 13-dimension Style Studio"),
        ("/tmp/tts_voiceover_mastering.ratelimit.lock", "Use ~/.cache/tech-video-studio/ratelimit_<provider>.lock"),
    ]
    violations: list[str] = []
    for doc in _all_doc_files():
        text = doc.read_text("utf-8")
        rel = doc.relative_to(PLUGIN_ROOT).as_posix()
        for token, reason in forbidden:
            if token in text:
                violations.append(f"{rel}: found stale '{token}' ({reason})")
    assert not violations, "Documentation drift detected:\n" + "\n".join(violations)


def test_required_updated_doc_contracts_present() -> None:
    vp_md = (PLUGIN_ROOT / "agents" / "video-producer.md").read_text("utf-8")
    assert "13-dimension" in vp_md
    assert "Stage 2B" in vp_md

    skill_md = (PLUGIN_ROOT / "skills" / "tech-video-production" / "SKILL.md").read_text("utf-8")
    assert "6 themes + 13-dimension Style Studio" in skill_md

    audio_md = (PLUGIN_ROOT / "skills" / "tech-video-production" / "references" / "audio-pipeline.md").read_text("utf-8")
    assert "~/.cache/tech-video-studio/ratelimit_<provider>.lock" in audio_md
    assert "jitter" in audio_md.lower()
    assert "emphasis" in audio_md
    assert "pauseAfterSec" in audio_md

    upstream_md = (PLUGIN_ROOT / "skills" / "tech-video-production" / "references" / "upstream-workflow.md").read_text("utf-8")
    assert "Stage 2B" in upstream_md
    assert "narrativeRole" in upstream_md
    assert "continuityGroup" in upstream_md

    swarm_md = (PLUGIN_ROOT / "skills" / "tech-video-production" / "references" / "swarm-playbook.md").read_text("utf-8")
    assert "9 reusable templates" in swarm_md
    assert "Stage 2B" in swarm_md


def test_no_internal_leaks_or_stale_skill_paths_in_docs_and_agents() -> None:
    forbidden = [
        ("hibot-engine", "Replace internal repo name with a generic example"),
        ("hibot_engine", "Replace internal repo name with a generic example"),
        ("HibotEngine", "Replace internal identifier with a generic example"),
        ("EngineKindHibot", "Replace internal identifier with a generic example"),
        ("/Users/bytedance", "Remove machine-specific absolute home paths"),
        (
            "~/.agents/skills/tech-video-production",
            "Use <skill-dir>/ or $SKILL/ instead of stale ~/.agents/skills/tech-video-production path",
        ),
    ]
    violations: list[str] = []
    for doc in _all_repo_doc_files():
        text = doc.read_text("utf-8")
        rel = doc.relative_to(REPO_ROOT).as_posix()
        for token, reason in forbidden:
            if token in text:
                violations.append(f"{rel}: found forbidden '{token}' ({reason})")
    assert not violations, "Open-source hygiene violations detected:\n" + "\n".join(violations)


def test_open_source_repo_root_files_present() -> None:
    license_file = REPO_ROOT / "LICENSE"
    gitattributes_file = REPO_ROOT / ".gitattributes"
    pyproject_file = PLUGIN_ROOT / "pyproject.toml"
    uv_lock_file = PLUGIN_ROOT / "uv.lock"

    assert license_file.is_file(), "Missing root LICENSE file"
    assert "MIT License" in license_file.read_text("utf-8")

    assert gitattributes_file.is_file(), "Missing root .gitattributes file"
    assert "assets/*.mp4 filter=lfs diff=lfs merge=lfs -text" in gitattributes_file.read_text("utf-8")

    assert pyproject_file.is_file(), "Missing plugin/pyproject.toml file"
    assert uv_lock_file.is_file(), "Missing plugin/uv.lock file"
    pyproject_text = pyproject_file.read_text("utf-8")
    assert "[dependency-groups]" in pyproject_text
    assert 'requires-python = ">=3.11,<3.14"' in pyproject_text
