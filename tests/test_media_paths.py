"""Media path resolution: files, folders, globs, anywhere on disk."""

import pytest

from vedit import media


@pytest.fixture
def footage(tmp_path):
    d = tmp_path / "Mis Vídeos" / "rodaje"
    d.mkdir(parents=True)
    for name in ["take10.mp4", "take2.MOV", "take1.mp4", "notes.txt", ".hidden.mp4", "._take1.mp4", "logo.png"]:
        (d / name).write_bytes(b"x")
    sub = d / "sub"
    sub.mkdir()
    (sub / "deep.mp4").write_bytes(b"x")
    return d


def names(files):
    return [f.name for f in files]


def test_folder_natural_order_and_filters(footage, tmp_path):
    files, roots = media.collect([footage], "video", tmp_path)
    assert names(files) == ["take1.mp4", "take2.MOV", "take10.mp4"]  # not recursive, no hidden/txt/png
    assert roots == [footage.resolve()]


def test_single_file_and_dedupe(footage, tmp_path):
    f = footage / "take2.MOV"
    files, roots = media.collect([f, footage, str(f)], "video", tmp_path)
    assert names(files) == ["take2.MOV", "take1.mp4", "take10.mp4"]
    assert roots[0] == f.resolve()


def test_glob_recursive(footage, tmp_path):
    files, roots = media.collect([str(footage / "**" / "*.mp4")], "video", tmp_path)
    assert "deep.mp4" in names(files) and "take1.mp4" in names(files)
    assert roots == [footage.resolve()]


def test_brackets_in_a_real_name_are_not_a_pattern(tmp_path):
    # NCS tracks: "Max Brhon - Cyberpunk [NCS Release].mp3" (a glob would read [..] as a set)
    d = tmp_path / "Max Brhon - Cyberpunk"
    d.mkdir()
    track = d / "Max Brhon - Cyberpunk [NCS Release].mp3"
    track.write_bytes(b"x")
    files, roots = media.collect([str(track)], "audio", tmp_path)
    assert files == [track.resolve()] and roots == [track.resolve()]
    # a pattern that names no real path is still a glob
    files, _ = media.collect([str(d / "*.mp3")], "audio", tmp_path)
    assert files == [track.resolve()]


def test_relative_paths_use_base(footage, tmp_path):
    files, _ = media.collect(["Mis Vídeos/rodaje/take1.mp4"], "video", tmp_path)
    assert files == [(footage / "take1.mp4").resolve()]


def test_env_var_expansion(footage, tmp_path, monkeypatch):
    monkeypatch.setenv("FOOTAGE", str(footage))
    files, _ = media.collect(["$FOOTAGE/take1.mp4"], "video", tmp_path)
    assert names(files) == ["take1.mp4"]


def test_images_kind(footage, tmp_path):
    files, _ = media.collect([footage], "image", tmp_path)
    assert names(files) == ["logo.png"]


def test_all_problems_reported(footage, tmp_path):
    with pytest.raises(media.MediaPathError) as e:
        media.collect([tmp_path / "missing.mp4", footage / "notes.txt", tmp_path / "empty*.mp4"], "video", tmp_path)
    assert len(e.value.problems) == 3
