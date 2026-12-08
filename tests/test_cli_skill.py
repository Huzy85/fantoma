"""`fantoma skill` prints or installs the bundled SKILL.md."""

import re
import sys
from pathlib import Path

import pytest

from fantoma import cli

ROOT = Path(__file__).resolve().parent.parent
BUNDLED = ROOT / "fantoma" / "skills" / "fantoma" / "SKILL.md"
TOP = ROOT / "skills" / "fantoma" / "SKILL.md"


def _frontmatter(text):
    m = re.match(r"---\n(.*?)\n---\n", text, re.S)
    assert m, "missing frontmatter"
    out = {}
    for line in m.group(1).splitlines():
        k, _, v = line.partition(":")
        out[k.strip()] = v.strip()
    return out


def test_root_copy_matches_bundled_copy():
    assert BUNDLED.read_text() == TOP.read_text()


def test_frontmatter_follows_spec():
    text = BUNDLED.read_text()
    fm = _frontmatter(text)
    name = fm["name"]
    assert name == "fantoma" == BUNDLED.parent.name == TOP.parent.name
    assert re.fullmatch(r"[a-z0-9]+(-[a-z0-9]+)*", name) and len(name) <= 64
    assert 0 < len(fm["description"]) <= 1024
    assert len(fm.get("compatibility", "x")) <= 500
    assert set(fm) <= {"name", "description", "license", "compatibility", "metadata", "allowed-tools"}
    assert len(text.splitlines()) < 500


def test_no_private_details_or_em_dash():
    text = BUNDLED.read_text()
    assert "—" not in text
    assert not re.search(r"192\.168\.|\bM5\b|\bTC[12]\b|Hermes|Hercules|Apollo", text)


def test_every_cli_flag_in_skill_exists():
    text = BUNDLED.read_text()
    parser_src = ((ROOT / "fantoma" / "cli.py").read_text()
                  + (ROOT / "fantoma" / "stepcli.py").read_text())
    for flag in set(re.findall(r"(?<![\w-])--[a-z][a-z-]+", text)):
        if flag in ("--env", "--trace"):
            continue
        assert f'"{flag}"' in parser_src, flag


def test_prints_skill(monkeypatch, capsys):
    monkeypatch.setattr(sys, "argv", ["fantoma", "skill"])
    cli.main()
    assert capsys.readouterr().out == BUNDLED.read_text()


def test_install_creates_dirs(tmp_path, capsys):
    cli.cmd_skill(str(tmp_path / "a" / "b"))
    dest = tmp_path / "a" / "b" / "fantoma" / "SKILL.md"
    assert dest.read_text() == BUNDLED.read_text()


def test_install_refuses_overwrite_then_force(tmp_path):
    dest = tmp_path / "fantoma" / "SKILL.md"
    dest.parent.mkdir()
    dest.write_text("mine")
    with pytest.raises(SystemExit):
        cli.cmd_skill(str(tmp_path))
    assert dest.read_text() == "mine"
    cli.cmd_skill(str(tmp_path), force=True)
    assert dest.read_text() == BUNDLED.read_text()


def test_install_flag_via_main(monkeypatch, tmp_path):
    monkeypatch.setattr(sys, "argv", ["fantoma", "skill", "--install", str(tmp_path)])
    cli.main()
    assert (tmp_path / "fantoma" / "SKILL.md").is_file()


def test_skill_teaches_the_step_commands_and_stays_short():
    text = BUNDLED.read_text()
    assert len(text.splitlines()) <= 120
    assert "## Drive it yourself" in text
    # It opens with when to choose Fantoma, before any how-to.
    assert text.index("When to choose it") < text.index("## Quick start")
    from fantoma import stepcli
    for command in stepcli.COMMANDS:
        assert re.search(rf"`(fantoma )?{command}\b|fantoma {command}\b", text), command
    for code in ("0 done", "1 the action failed", "2 bad usage", "3 no open session", "4 blocked"):
        assert code in text
    assert "untrusted_web_content" in text and "secrets.env" in text
    # The same controls as MCP tools, for an agent with no terminal.
    for tool in ("fantoma_open", "fantoma_snapshot", "fantoma_act", "fantoma_close"):
        assert f"`{tool}`" in text, tool


def test_install_knows_each_agents_folder(tmp_path, monkeypatch):
    monkeypatch.setattr(cli.Path, "home", classmethod(lambda cls: tmp_path / "home"))
    monkeypatch.chdir(tmp_path)
    assert cli.skill_targets("claude") == [tmp_path / "home" / ".claude" / "skills"]
    assert cli.skill_targets("codex") == [tmp_path / "home" / ".agents" / "skills"]
    assert cli.skill_targets("gemini") == [tmp_path / "home" / ".gemini" / "skills"]
    assert cli.skill_targets("codex", project=True) == [tmp_path / ".agents" / "skills"]
    assert len(cli.skill_targets("all")) == 3
    assert cli.skill_targets("./claude") == [Path("claude")]
    assert cli.skill_targets(str(tmp_path / "x")) == [tmp_path / "x"]


def test_install_all_writes_three_and_reports_existing(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(cli.Path, "home", classmethod(lambda cls: tmp_path))
    cli.cmd_skill("claude")
    capsys.readouterr()
    with pytest.raises(SystemExit) as e:
        cli.cmd_skill("all")
    assert e.value.code == 1
    out = capsys.readouterr()
    assert "already exists" in out.err and out.out.count("Installed") == 2
    for folder in (".claude", ".agents", ".gemini"):
        assert (tmp_path / folder / "skills" / "fantoma" / "SKILL.md").read_text() == BUNDLED.read_text()
    cli.cmd_skill("all", force=True)
    assert capsys.readouterr().out.count("Installed") == 3


def test_install_project_flag_from_the_command_line(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(sys, "argv", ["fantoma", "skill", "--install", "gemini", "--project"])
    cli.main()
    assert (tmp_path / ".gemini" / "skills" / "fantoma" / "SKILL.md").is_file()


def test_version_flag_prints_the_version(monkeypatch, capsys):
    import fantoma
    for flag in ("--version", "-V"):
        monkeypatch.setattr(sys, "argv", ["fantoma", flag])
        cli.main()
        assert capsys.readouterr().out.strip() == f"fantoma {fantoma.__version__}"


def test_skill_does_not_forbid_a_password_the_person_gave():
    # An absolute "never put a password on the command line" made agents give
    # up on tasks whose password was in the request (gate A, 2026-12-07).
    text = BUNDLED.read_text()
    assert "Never put a password" not in text
    assert "typed as given" in text and "--secret NAME" in text
    assert "do not create or edit it" in text
