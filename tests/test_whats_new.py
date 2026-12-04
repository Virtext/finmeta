from finmeta.engine.whats_new import changelog_path, parse


def _v(ver, body="### New\n- Thing.\n"):
    return f"## [{ver}] - 2026-01-01\n\n{body}\n"


def test_parses_versions_newest_first_and_skips_unreleased():
    text = "# Changelog\n\n## [Unreleased]\n\n### New\n- X\n\n" + _v("2.3.0") + _v("2.2.0") + _v("2.1.0")
    out = parse(text)
    assert len(out) == 3
    assert out[0]["version"] == "2.3.0"
    assert out[0]["date"] == "2026-01-01"
    assert out[0]["sections"] == {"New": ["Thing."]}


def test_summary_line_wins_over_first_bullet():
    assert parse(_v("1.0.0", "> Short.\n\n### New\n- Long bullet.\n"))[0]["summary"] == "Short."


def test_summary_falls_back_to_first_bullet():
    assert parse(_v("1.0.0", "### Fixed\n- First.\n- Second.\n"))[0]["summary"] == "First."


def test_limit_five():
    assert len(parse("".join(_v(f"1.{i}.0") for i in range(7)))) == 5


def test_version_without_sections():
    out = parse("## [1.0.0] - 2026-01-01\n\nJust prose.\n")
    assert out[0]["sections"] == {}
    assert out[0]["summary"] == ""


def test_unknown_section_kept():
    out = parse(_v("1.0.0", "### Security\n- Patched.\n"))
    assert out[0]["sections"] == {"Security": ["Patched."]}


def test_real_changelog_parses():
    out = parse(changelog_path().read_text(encoding="utf-8"))
    assert out and all(v["version"] for v in out)
