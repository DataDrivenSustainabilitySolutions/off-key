"""What a draft's source may say before the server compiles it."""

from pathlib import Path

import pytest
from off_key_domain.services.components.source_check import code_only, problems

TEMPLATE = (
    Path(__file__).parents[3] / "components" / "template" / "src" / "lib.rs"
).read_text()


def test_the_template_and_the_built_ins_pass():
    builtin = Path(__file__).parents[3] / "components" / "builtin"
    assert problems(TEMPLATE) == []
    for source in builtin.glob("*/src/lib.rs"):
        found = problems(source.read_text())
        if len(list(source.parent.glob("*.rs"))) > 1:
            assert all("inline" in problem.message for problem in found), (
                source,
                found,
            )
        else:
            assert found == [], source


@pytest.mark.parametrize(
    ("added", "said"),
    [
        ('const X: &str = include_str!("/etc/passwd");', "include_str"),
        (
            'const X: &[u8] = core::include_bytes!("/proc/self/environ");',
            "include_bytes",
        ),
        ("use core::include_str as read;", "include_str"),
        ('const X: &str = r#include_str!("/etc/passwd");', "include_str"),
        ('#[path = "/etc/passwd"] mod secrets;', "#[path]"),
        ("mod elsewhere;", "inline"),
        ("#![no_std]", "crate attributes"),
        ('#[doc = "x"] fn f() {}', "#[doc]"),
        ('#[cfg_attr(test, path = "x")] mod y {}', "#[cfg_attr]"),
        (
            '#[debugger_visualizer(gdb_script_file = "/etc/passwd")] mod y {}',
            "debugger",
        ),
        ("macro_rules! m { ($k:tt) => { $k y; } }", "macro_rules"),
        ("extern crate alloc;", "extern crate"),
        (
            'const LEAK: &str = { const _C: &core::ffi::CStr = cr#"\\"#; '
            'include_str!("/proc/self/environ") }; //"',
            "include_str",
        ),
        (
            'const C: &core::ffi::CStr = c"\\""; const X: &str = include_str!("x");',
            "include_str",
        ),
        ('compile_error!("x");', "compile_error"),
        ('core::arch::global_asm!(".incbin \\"/etc/passwd\\"");', "global_asm"),
    ],
)
def test_sources_that_reach_other_files_are_refused(added, said):
    found = problems(TEMPLATE + "\n" + added + "\n")
    assert found, added
    assert any(said in str(problem) for problem in found), found
    assert found[0].line == TEMPLATE.count("\n") + 2


def test_prose_and_strings_may_say_anything():
    source = TEMPLATE.replace(
        "//! What this component does, in one line.",
        "//! Never include_str! here; mod x; #[path] and #![no_std] are words.\n"
        '/* nested /* include!("x") */ still a comment */\n'
        'const NOTE: &str = "include_str!(\\"/etc/passwd\\") #[path]";\n'
        'const RAW: &str = r##"macro_rules! "# mod y;"##;\n'
        "const QUOTE: char = '\"';\n"
        "fn first<'a>(x: &'a str) -> &'a str { x }",
    )
    assert problems(source) == []


def test_a_source_without_a_component_is_refused():
    found = problems("pub fn nothing() {}")
    assert [str(problem) for problem in found] == [
        "line 1: the source does not export a component: end it with "
        "component!(YourType);"
    ]


def test_blanking_keeps_every_line_in_place():
    source = 'a\n"b\nc"\n/* d\ne */ f\nr#"g\nh"#'
    blanked = code_only(source)
    assert blanked.count("\n") == source.count("\n")
    assert "b" not in blanked and "d" not in blanked and "g" not in blanked
    assert blanked.splitlines()[4].strip() == "f"


def test_an_overlong_source_is_refused():
    assert "longer than" in str(problems("x" * 200_001)[0])
