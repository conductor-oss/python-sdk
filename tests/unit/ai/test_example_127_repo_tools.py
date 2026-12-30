"""Unit tests for the Gradle report parser in example 127's repository tools.

The parser reads Gradle's ``dependencies`` text report, which is the part most
likely to break when Gradle changes its output, so it is pinned here with a fixed
report instead of a Gradle run."""

from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest

pytest.importorskip("tomllib")  # the tools read poetry.lock with tomllib (Python 3.11+)


def _load_repo_tools():
    py_root = Path(__file__).resolve().parents[3]
    src = py_root / "examples" / "agents" / "_repo_tools.py"
    spec = importlib.util.spec_from_file_location("repo_tools_127", src)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


REPORT = """
------------------------------------------------------------
Project ':server'
------------------------------------------------------------

runtimeClasspath - Runtime classpath of source set 'main'.
+--- org.apache.logging.log4j:log4j-core -> 2.25.5
|    \\--- org.apache.logging.log4j:log4j-api:2.25.5
+--- org.codehaus.jettison:jettison:{strictly 1.5.4} -> 1.5.4
+--- project ':core'
|    +--- org.apache.logging.log4j:log4j-core -> 2.25.5 (*)
|    +--- io.netty:netty-codec-http:4.1.100.Final
|    |    \\--- io.netty:netty-buffer:4.1.100.Final
|    +--- com.fasterxml.jackson:jackson-bom:2.17.0 (c)
|    \\--- org.springframework.boot:spring-boot-dependencies:3.3.0 (n)
\\--- io.netty:netty-buffer:4.1.100.Final

(*) - Indicates repeated occurrences of a transitive dependency subtree.
"""


def test_the_parser_reads_versions_and_whether_the_module_declares_a_package():
    packages, _ = _load_repo_tools()._parse_gradle_tree(REPORT)
    assert packages["org.apache.logging.log4j:log4j-core"] == {
        "name": "org.apache.logging.log4j:log4j-core", "version": "2.25.5", "direct": True,
    }
    # The resolved version wins, and {strictly ...} is read as the version.
    assert packages["org.codehaus.jettison:jettison"]["version"] == "1.5.4"
    # Pulled in transitively first and declared by the module too: direct.
    assert packages["io.netty:netty-buffer"]["direct"] is True
    assert packages["io.netty:netty-codec-http"]["direct"] is False
    # Constraints (c) and dependencies not resolved (n) are not packages.
    assert "com.fasterxml.jackson:jackson-bom" not in packages
    assert "org.springframework.boot:spring-boot-dependencies" not in packages


def test_the_parser_records_who_pulls_each_package_in():
    tools = _load_repo_tools()
    _, parents = tools._parse_gradle_tree(REPORT)
    assert parents["org.apache.logging.log4j:log4j-api"] == ["org.apache.logging.log4j:log4j-core"]
    assert parents["org.apache.logging.log4j:log4j-core"] == [tools.MODULE, "project ':core'"]
    assert parents["io.netty:netty-buffer"] == ["io.netty:netty-codec-http", tools.MODULE]
    assert parents["project ':core'"] == [tools.MODULE]


def test_the_parser_ignores_text_that_is_not_a_dependency_line():
    packages, parents = _load_repo_tools()._parse_gradle_tree("No dependencies\n\nBUILD SUCCESSFUL\n")
    assert packages == {} and parents == {}
