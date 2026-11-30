"""End to end: job file with media outside the project -> FCPXML in output/."""

import json
import shutil
import xml.etree.ElementTree as ET

import pytest

from vedit import job as jobmod
from vedit import project
from vedit.cli import main


@pytest.fixture
def external(tmp_path_factory, media_dir):
    """Media in a folder outside the project, with a space and accent in the path."""
    d = tmp_path_factory.mktemp("ext") / "Mis Vídeos"
    (d / "raw").mkdir(parents=True)
    (d / "music").mkdir()
    shutil.copy(media_dir / "clip_A_portrait.mp4", d / "raw" / "take1.mp4")
    shutil.copy(media_dir / "music_120bpm.wav", d / "music" / "track.wav")
    shutil.copy(media_dir / "logo.png", d / "logo.png")
    return d


def write_job(vroot, text):
    p = vroot / "jobs" / "vlog.yaml"
    p.parent.mkdir(exist_ok=True)
    p.write_text(text, encoding="utf-8")
    return p


def test_job_with_external_media(vroot, external, capsys):
    job = write_job(vroot, f"""
media_root: {external.as_posix()}
sources: [raw/]
assets:
  music: music/track.wav
  images: [logo.png]
format: portrait
silence: {{padding: 0.1}}
""")
    assert main(["silence", str(job)]) == 0
    out = vroot / "output" / "vlog"
    xml = out / "vlog_silence_v001.fcpxml"
    report = json.loads((out / "vlog_silence_v001.json").read_text(encoding="utf-8"))
    assert report["params"]["padding"] == 0.1
    assert report["sources"][0]["path"].endswith("take1.mp4")

    root = ET.fromstring(xml.read_text(encoding="utf-8").split("\n", 2)[2])
    src = root.find(".//media-rep").get("src")
    assert src.startswith("file:///") and "Mis%20V%C3%ADdeos/raw/take1.mp4" in src
    assert len(root.findall(".//spine/asset-clip")) == 10

    # The external folders are now protected originals.
    roots = [str(p).lower() for p in project.media_roots()]
    assert str((external / "raw").resolve()).lower() in roots
    assert str((external / "logo.png").resolve()).lower() in roots

    # A second run never overwrites: it gets a new version.
    assert main(["silence", str(job)]) == 0
    assert (out / "vlog_silence_v002.fcpxml").exists()


def test_direct_paths_without_job(vroot, external, capsys):
    assert main(["silence", str(external / "raw" / "*.mp4"), "--format", "square", "--name", "quick",
                 "--pace", "fast"]) == 0
    xml = (vroot / "output" / "quick" / "quick_silence_v001.fcpxml").read_text(encoding="utf-8")
    assert 'width="1080" height="1080"' in xml


def test_dry_run_writes_nothing(vroot, external, capsys):
    assert main(["silence", str(external / "raw"), "--dry-run"]) == 0
    assert not any((vroot / "output").iterdir())


def test_missing_paths_are_all_reported(vroot, tmp_path, capsys):
    job = write_job(vroot, f"""
sources: [{(tmp_path / 'nope.mp4').as_posix()}]
assets: {{music: [{(tmp_path / 'gone').as_posix()}]}}
""")
    assert main(["silence", str(job)]) == 1
    err = capsys.readouterr().err
    assert "sources: path not found" in err and "assets.music: path not found" in err


def test_job_rejects_unknown_keys(vroot):
    job = write_job(vroot, "sources: [a.mp4]\nsorces_typo: 1\n")
    with pytest.raises(jobmod.JobError):
        jobmod.load_job(job)


def test_probe_job(vroot, external, capsys):
    job = write_job(vroot, f"media_root: {external.as_posix()}\nsources: [raw]\nassets: {{music: music}}\n")
    assert main(["probe", str(job)]) == 0
    out = capsys.readouterr().out
    assert "sources (1)" in out and "assets.music (1)" in out and "1080x1920" in out
