"""The header is the contract: C, Python and the MATLAB file all answer to it."""

import re

import pytest

from soxe.device import _TYPES, HEADER, LIB, ROOT, DaqError, constant, parse_header

PROTOTYPES = parse_header(HEADER.read_text())


def test_header_stays_within_what_loadlibrary_documents():
    text = re.sub(r"/\*.*?\*/", "", HEADER.read_text(), flags=re.S)
    for banned in ("struct", "enum", "typedef", "...", "**", "#include", "(*"):
        assert banned not in text, banned
    assert len(PROTOTYPES) >= 25
    for name, args in PROTOTYPES.items():
        assert hasattr(LIB, name)
        for kind, arg in args:
            assert kind in _TYPES, f"{name}({arg}): {kind}"


def test_parser_rejects_what_it_cannot_bind():
    with pytest.raises(ValueError):
        parse_header("struct s { int a; }; int sxd_x(struct s v);")
    with pytest.raises(ValueError):
        parse_header("double sxd_x(int a);")


def split_arguments(text: str) -> list[str]:
    parts, depth, quoted, start = [], 0, False, 0
    for k, c in enumerate(text):
        if c == "'" and (quoted or text[k - 1] not in ".)]"):  # quote, not transpose
            quoted = not quoted
        elif quoted:
            continue
        elif c in "([{":
            depth += 1
        elif c in ")]}":
            if depth == 0:
                return [*parts, text[start:k].strip()]
            depth -= 1
        elif c == "," and depth == 0:
            parts.append(text[start:k].strip())
            start = k + 1
    raise AssertionError("unbalanced call")


def test_matlab_wrapper_matches_the_header():
    """A static check only. The file has never been run in MATLAB."""
    source = (ROOT / "matlab" / "SoxeDaq.m").read_text()
    assert source.startswith("% NEVER RUN IN MATLAB")
    code = re.sub(r"\.\.\.\s*\n\s*", "", "\n".join(line for line in source.splitlines()
                                                    if not line.lstrip().startswith("%")))
    calls = [split_arguments(code[m.end():]) for m in re.finditer(r"calllib\(", code)]
    assert len(calls) == code.count("calllib(") >= 15
    for call in calls:
        name = call[1].strip("'")
        assert name in PROTOTYPES, name
        assert len(call) - 2 == len(PROTOTYPES[name]), f"{name}: {call}"


def test_errors_carry_name_and_reason(dev):
    with pytest.raises(DaqError) as err:
        dev.task().start()
    assert err.value.code == constant("ERR_STATE")
    assert "no channels" in str(err.value)
