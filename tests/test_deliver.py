"""Delivery next to the footage (vedit.deliver), the write exception for it, and workout jobs from a folder."""

import json
import shutil
import subprocess
from pathlib import Path

import pytest

from vedit import cli, deliver as dl, project
from vedit import workout_job as wj
from vedit.tools import find_exe

ROOT = Path(__file__).resolve().parents[1]


def _footage(vroot: Path, name: str = "Dia 7") -> Path:
    d = vroot / "footage" / name
    d.mkdir(parents=True)
    project.register_media_roots([d])
    return d


def test_only_new_files_in_the_delivery_folders_of_a_media_folder(vroot):
    day = _footage(vroot)
    (day / "clip.mp4").write_bytes(b"x")
    ok = project.check_delivery(day / "Export" / "dia7.mp4")
    assert ok.name == "dia7.mp4"
    assert project.check_delivery(day / "Archivos de edición" / "dia7.fcpxml")
    assert project.check_delivery(day / "archivos de edición" / "x.srt")  # case as on Windows
    for bad in (day / "dia7.mp4", day / "Otra" / "x.mp4", vroot / "elsewhere" / "Export" / "x.mp4"):
        with pytest.raises(project.UnsafeWriteError):
            project.check_delivery(bad)
    (day / "Export").mkdir()
    (day / "Export" / "dia7.mp4").write_bytes(b"old")
    with pytest.raises(project.UnsafeWriteError, match="overwrite"):
        project.check_delivery(day / "Export" / "dia7.mp4")
    with pytest.raises(project.UnsafeWriteError):  # the normal rule still holds there
        project.check_writable(day / "Export" / "other.mp4")
    project.register_media_roots([day / "Export" / "dia7.mp4"])  # our own output is not an original
    assert all("Export" not in str(p) for p in project.media_roots())
    assert dl.free_path(day / "Export", "dia7.mp4").name == "dia7_v2.mp4"


def test_post_text_and_credits():
    assert dl.day_number("Dia 95") == 95 and dl.day_number("dia120") == 120 and dl.day_number("Día 3") == 3
    assert dl.day_number("Terrario") is None
    credits, missing = dl.music_credits(["E:/M/ES_Track - Artist.mp3", "E:/M/a.mp3", "E:/M/b.mp3"],
                                        lambda f: "Music by X from Pixabay" if f.endswith("a.mp3") else None)
    assert credits == "Música:\nMusic by X from Pixabay\nhttps://www.epidemicsound.com" and missing == ["b.mp3"]
    text = dl.description(95, "después de Japón", credits)
    assert text.startswith("Día 95, después de Japón! de ver si puedo ponerme mamey haciendo 20 minutos")
    assert "¡Se aceptan comentarios constructivos!" in text and text.rstrip().endswith("#ejercicioencasa #dia95 #motivacion")
    assert dl.description(4, None, "").startswith("Día 4, de ver si")


def test_final_video_settings_follow_the_platform_guides():
    v = dl.video_args(30000, 1001)
    assert v[v.index("-b:v") + 1] == "16000k" and v[v.index("-maxrate") + 1] == "20000k"
    assert v[v.index("-profile:v") + 1] == "high" and v[v.index("-g") + 1] == "60"
    f = dl.loudnorm_filter({"input_i": "-20", "input_tp": "-3", "input_lra": "5", "input_thresh": "-30",
                            "target_offset": "0.2"})
    assert "I=-14.0" in f and "measured_I=-20" in f and "linear=true" in f


def test_fcpxml_caption_layer_is_pointed_at_its_copy(tmp_path):
    from vedit.exporters.fcpxml import file_url

    old, new = tmp_path / "out" / "a_captions.mov", tmp_path / "Dia 7" / "Archivos de edición" / "dia7_subtitulos.mov"
    text = f'<asset src="{file_url(tmp_path / "clip.mp4")}"/><asset src="{file_url(old)}"/>'
    out = dl.fcpxml_with_layer(text, old, new)
    assert file_url(new) in out and file_url(old) not in out and file_url(tmp_path / "clip.mp4") in out
    with pytest.raises(ValueError):
        dl.fcpxml_with_layer(text, tmp_path / "other.mov", new)


def test_fcpxml_timer_layer_is_pointed_at_its_copy_too(tmp_path):
    from vedit import report as rp
    from vedit.exporters.fcpxml import file_url

    files = rp.outputs_for(tmp_path / "out" / "a_edit_v002.json")
    assert files["timer"].name == "a_edit_v002_timer.mov"  # the name cli._timer_layer renders
    edit = tmp_path / "Dia 100" / "Archivos de edición"
    text = f'<asset src="{file_url(files["captions"])}"/><asset src="{file_url(files["timer"])}"/>'
    out = dl.fcpxml_with_layer(text, files["captions"], edit / "dia100_subtitulos.mov")
    out = dl.fcpxml_with_layer(out, files["timer"], edit / "dia100_timer.mov")
    assert file_url(edit / "dia100_subtitulos.mov") in out and file_url(edit / "dia100_timer.mov") in out
    assert file_url(files["captions"]) not in out and file_url(files["timer"]) not in out


def test_workout_job_from_a_day_folder(tmp_path):
    day = tmp_path / "Dias 91 a 120" / "Dia 96"
    day.mkdir(parents=True)
    for n in ("DJI_0002_D.MP4", "DJI_0001_D.MP4", "DJI_0001_D.LRF", "Dia96.mov", "macros.jpeg", "notas.txt"):
        (day / n).write_bytes(b"")
    (day / "Export").mkdir()
    (day / "Export" / "dia96.mp4").write_bytes(b"")
    clips, pics = wj.day_files(day)
    assert [c.name for c in clips] == ["DJI_0001_D.MP4", "DJI_0002_D.MP4"] and [p.name for p in pics] == ["macros.jpeg"]
    template = (ROOT / "jobs" / "_workout.yaml").read_text(encoding="utf-8")
    name, text = wj.job_text(day, Path("E:/Musica/ES_Song.mp3"), "legs", template=template)
    assert name == "dia96"
    import yaml

    from vedit.job import Job
    job = Job.model_validate(yaml.safe_load(text))
    assert job.name == "dia96" and [Path(s).name for s in job.sources] == ["DJI_0001_D.MP4", "DJI_0002_D.MP4"]
    assert [Path(b).name for b in job.assets.broll][-2:] == ["DJI_0001_D.MP4", "DJI_0002_D.MP4"]
    assert [Path(i).name for i in job.assets.images] == ["macros.jpeg"]
    assert Path(job.assets.music[-1]).name == "ES_Song.mp3" and len(job.assets.music) == 2
    assert "Day 96 of my" in job.brief and "legs" in job.brief and "<NNN>" not in text
    with pytest.raises(ValueError, match="day number"):
        wj.job_text(tmp_path, Path("x.mp3"), template=template)


def _probe(path: Path) -> dict:
    r = subprocess.run([find_exe("ffprobe"), "-v", "error", "-count_frames", "-show_entries",
                        "stream=codec_type,codec_name,width,height,nb_read_frames,sample_rate", "-of", "json",
                        str(path)], capture_output=True, text=True, check=True)
    return {s["codec_type"]: s for s in json.loads(r.stdout)["streams"]}


def test_cli_deliver_writes_resolve_files_and_the_final_video(vroot, media_dir, monkeypatch, capsys):
    from dataclasses import replace

    from vedit import preview as pv
    monkeypatch.setattr(dl, "FINAL", dl.Final(preset="ultrafast"))  # same steps, faster
    fast = replace(pv.MASTER, piece_video=("-c:v", "libx264", "-preset", "ultrafast", "-crf", "20"),
                   final_video=("-c:v", "libx264", "-preset", "ultrafast", "-crf", "20", "-pix_fmt", "yuv420p"))
    monkeypatch.setattr(pv, "MASTER", fast)
    day = vroot / "footage" / "Dia 7"
    day.mkdir(parents=True)
    clip = day / "DJI_0001.mp4"
    shutil.copyfile(media_dir / "clip_B_landscape.mp4", clip)
    assert cli.main(["silence", str(clip), "--format", "portrait", "--name", "dia7"]) == 0
    js = next((vroot / "output" / "dia7").glob("*_silence_v001.json"))
    frames = json.loads(js.read_text(encoding="utf-8"))["timeline"]["frames"]
    assert cli.main(["deliver", str(js), "--to", str(day), "--dry-run"]) == 0
    assert not (day / "Export").exists()
    assert cli.main(["deliver", str(js), "--to", str(day), "--yes"]) == 0
    edit, export = day / "Archivos de edición", day / "Export"
    assert (edit / "dia7.fcpxml").exists() and (edit / "dia7_reporte.md").exists()
    s = _probe(export / "dia7.mp4")
    assert (s["video"]["width"], s["video"]["height"]) == (1080, 1920) and s["video"]["codec_name"] == "h264"
    assert int(s["video"]["nb_read_frames"]) == frames and s["audio"]["sample_rate"] == "48000"
    assert (export / "descripcion.txt").read_text(encoding="utf-8").startswith("Día 7, de ver si")
    assert not list((vroot / "cache" / "deliver").glob("*/*"))  # work files removed
    capsys.readouterr()
    assert cli.main(["deliver", str(js), "--to", str(day), "--dry-run"]) == 0  # again: new names, nothing replaced
    out = capsys.readouterr().out
    assert "Export/dia7_v2.mp4" in out and "dia7_v2.fcpxml" in out
    assert cli.main(["deliver", str(js), "--to", str(vroot / "output"), "--dry-run"]) == 1  # not a media folder


def test_storyboard_tiles_show_what_each_segment_shows():
    from test_workout import plan_for, set_digest

    from vedit import storyboard as sb

    d = set_digest()
    p = plan_for(d, show="demo")
    set_id = next(s.id for s in d.segments if s.kind == "set")
    p.titles = [__import__("vedit.plan", fromlist=["PlanTitle"]).PlanTitle(text="10 Sentadillas", over=set_id,
                                                                            reason="the set")]
    ts = sb.tiles(p, d)
    assert [t["id"] for t in ts] == [s.id for s in p.segments] and [t["n"] for t in ts] == list(range(1, len(ts) + 1))
    st = next(t for t in ts if t["id"] == set_id)
    assert st["title"] == "10 Sentadillas" and st["show"] == "demo"
    assert st["seconds"] == pytest.approx(180 / 30)  # middle of the shown rep (150-210)
    assert next(t for t in ts if t["id"] != set_id)["text"] == "Vamos."


def test_profiles_keep_the_footage_quality():
    from vedit import deliver as dl
    assert dl.final_for(None, 1080, 1920, 30) is dl.FINAL
    t = dl.final_for("tiktok", 2160, 3840, 29.97)
    assert t.size == (1080, 1920) and t.video_kbps == 16000  # the apps re-compress: 1080 short side
    assert dl.final_for("instagram", 1080, 1920, 30).size is None
    y = dl.final_for("youtube", 3840, 2160, 29.97)
    assert y.size is None and y.video_kbps == 45000 and y.level == "5.1"
    assert dl.final_for("youtube", 3840, 2160, 59.94).video_kbps == 68000
    assert dl.final_for("youtube", 1920, 1080, 30).video_kbps == 16000
    assert "scale=1080:1920:flags=lanczos" in " ".join(dl.video_args(30, 1, t))
    assert "5.1" in dl.video_args(30, 1, y)


def test_h264_level_fits_the_size_and_rate():
    assert dl.final_for("youtube", 1920, 1080, 30).level == "4.1"  # 32 Mbit buffer: over 4.0's 31.25
    assert dl.final_for("youtube", 1080, 1920, 59.94).level == "4.2"
    assert dl.final_for("youtube", 2560, 1440, 30).level == "5.0"
    assert dl.final_for("youtube", 3840, 2160, 59.94).level == "5.2"
    y = dl.final_for("youtube", 1728, 3072, 29.97)  # DJI vertical: 621k macroblocks/s, over 5.0's 590k
    assert y.video_kbps == 24000 and y.level == "5.1"


def _tl_on(w: int, h: int, tw: int = 1080, th: int = 1920):
    from fractions import Fraction

    from vedit.probe import MediaInfo
    from vedit.timeline import Clip, Timeline
    m = MediaInfo(path="E:/x/DJI_0001.MP4", kind="video", size=1, hash="h", duration=60.0, fps="30000/1001",
                  frames=1798, width=w, height=h)
    return Timeline("t", Fraction(30000, 1001), tw, th, [Clip(m, "V1", 0, 900, src_in=0)])


def test_youtube_is_made_at_the_cameras_size():
    assert dl.footage_size(_tl_on(1728, 3072)) == (1728, 3072)  # DJI vertical on the 1080x1920 workout timeline
    assert dl.footage_size(_tl_on(3240, 5760)) == (2160, 3840)  # never above 4K
    assert dl.footage_size(_tl_on(3840, 2160)) == (1080, 1920)  # landscape on portrait (blur): no detail to gain
    assert dl.footage_size(_tl_on(720, 1280)) == (1080, 1920)  # smaller footage: never scaled up
    assert dl.footage_size(_tl_on(1080, 1920)) == (1080, 1920)


def test_render_at_a_size_above_the_timeline(vroot, media_dir):
    from fractions import Fraction

    from vedit import preview as pv
    from vedit.probe import probe
    from vedit.timeline import Clip, Timeline, Title
    m = probe(media_dir / "clip_A_portrait.mp4")  # 1080x1920
    tl = Timeline("big", Fraction(m.fps), 540, 960, [Clip(m, "V1", 0, 20, src_in=0)],
                  titles=[Title("DÍA 7", "V3", 0, 20)])
    assert dl.footage_size(tl) == (1080, 1920)
    out = vroot / "output" / "big.mp4"
    pv.render(tl, out, size=(1080, 1920))
    r = subprocess.run([find_exe("ffprobe"), "-v", "error", "-count_frames", "-select_streams", "v",
                        "-show_entries", "stream=width,height,nb_read_frames", "-of", "csv=p=0", str(out)],
                       capture_output=True, text=True, check=True)
    assert r.stdout.strip() == "1080,1920,20"


def test_post_text_puts_credits_before_the_hashtags(tmp_path):
    from vedit import deliver as dl
    post = "Tres trucos para editar más rápido.\n\n#edicion #davinci"
    assert dl.post_text(post, "Música:\nX - Y") == ("Tres trucos para editar más rápido.\n\nMúsica:\nX - Y\n\n"
                                                    "#edicion #davinci\n")
    assert dl.post_text("Hola.", "") == "Hola.\n"
    stock = tmp_path / "stock" / "job"
    stock.mkdir(parents=True)
    (stock / "credits.txt").write_text("W1_pixabay_5.mp4: Video de ana en Pixabay - https://p/5\n"
                                       "W2_pixabay_6.mp4: Video de leo en Pixabay - https://p/6\n", encoding="utf-8")
    got = dl.stock_credits([str(stock / "W1_pixabay_5.mp4"), "D:/other.mp4"], tmp_path / "stock")
    assert got == "B-roll:\nVideo de ana en Pixabay - https://p/5"
