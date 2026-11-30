"""Write-safety rules: only allowed folders, never overwrite, protect originals."""

import pytest

from vedit import project
from vedit.project import UnsafeWriteError


def test_write_only_in_allowed_dirs(vroot):
    assert project.write_new(vroot / "output" / "j" / "a.fcpxml", "x").exists()
    for bad in [vroot / "input" / "a.txt", vroot / "docs" / "a.txt", vroot.parent / "elsewhere.txt"]:
        with pytest.raises(UnsafeWriteError):
            project.write_new(bad, "x")


def test_never_overwrites(vroot):
    p = vroot / "output" / "a.txt"
    project.write_new(p, "one")
    with pytest.raises(UnsafeWriteError):
        project.write_new(p, "two")
    assert p.read_text() == "one"


def test_next_version(vroot):
    d = vroot / "output" / "job"
    assert project.next_version(d, "job_silence", ".fcpxml")[1] == 1
    project.write_new(d / "job_silence_v001.fcpxml", "")
    project.write_new(d / "job_silence_v007.json", "")
    path, n = project.next_version(d, "job_silence", ".fcpxml")
    assert n == 8 and path.name == "job_silence_v008.fcpxml"


def test_register_media_roots(vroot, tmp_path_factory):
    ext = tmp_path_factory.mktemp("Footage")
    (ext / "a.mp4").write_bytes(b"x")
    project.register_media_roots([ext, ext / "a.mp4", vroot / "input" / "x.mp4", vroot / "tests" / "m"])
    project.register_media_roots([ext])  # idempotent
    assert project.media_roots() == [ext.resolve()]  # file inside a known folder is not added again


def test_registered_roots_are_not_writable(vroot, tmp_path_factory):
    ext = tmp_path_factory.mktemp("Footage")
    project.register_media_roots([ext])
    # Even if someone pointed an output folder at original footage, it is refused.
    with pytest.raises(UnsafeWriteError):
        project.check_writable(ext / "out.fcpxml")
