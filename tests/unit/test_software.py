from pathlib import Path

from terrascope.storage.software import describe_software, hash_source


def test_the_hash_follows_the_code_but_not_the_line_endings(tmp_path: Path) -> None:
    file = tmp_path / "a.py"
    file.write_bytes(b"x = 1\ny = 2\n")
    first = hash_source(tmp_path)
    file.write_bytes(b"x = 1\r\ny = 2\r\n")
    assert hash_source(tmp_path) == first
    file.write_bytes(b"x = 1\ny = 3\n")
    assert hash_source(tmp_path) != first


def test_a_renamed_file_changes_the_hash(tmp_path: Path) -> None:
    (tmp_path / "a.py").write_bytes(b"x")
    first = hash_source(tmp_path)
    (tmp_path / "a.py").rename(tmp_path / "b.py")
    assert hash_source(tmp_path) != first


def test_the_description_names_the_libraries_that_calculate() -> None:
    _, details = describe_software()
    assert {"numpy", "pandas", "pyarrow"} <= details["packages"].keys()
