import pytest

from pagent.acceptance import AcceptanceSpec, Check, SpecError, parse_acceptance, render_acceptance


def spec(**kw):
    base = dict(criteria=["分页从第 1 页开始"], checks=[Check(name="unit", argv=["python3", "-m", "unittest", "-q"])], protected_paths=["tests/"])
    base.update(kw)
    return AcceptanceSpec(**base)


def test_render_parse_roundtrip():
    s = spec(base_sha="abc")
    assert parse_acceptance(render_acceptance(s)) == s


def test_fingerprint_ignores_base_sha_but_not_checks():
    assert spec(base_sha="a").fingerprint() == spec(base_sha="b").fingerprint()
    other = spec(checks=[Check(name="unit", argv=["python3", "-m", "unittest", "discover", "-s", "contracts"])])
    assert other.fingerprint() != spec().fingerprint()


@pytest.mark.parametrize("path", ["/etc/passwd", "../outside", "a/../../b"])
def test_protected_paths_must_be_repo_relative(path):
    with pytest.raises(ValueError):
        spec(protected_paths=[path])


def test_requires_criteria_and_checks():
    with pytest.raises(ValueError):
        spec(criteria=["  "])
    with pytest.raises(ValueError):
        spec(checks=[])


def test_parse_rejects_missing_or_duplicate_block():
    with pytest.raises(SpecError):
        parse_acceptance("no block here")
    doc = render_acceptance(spec())
    with pytest.raises(SpecError):
        parse_acceptance(doc + "\n" + doc)
