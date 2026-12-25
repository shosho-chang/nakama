"""FB 宣傳貼文審核頁的圖片區：資料層（thousand_sunny.social_post_images）＋路由。

fixture 照 2026-12-12 G 槽上毛巾那集的樣子建：final/ 有定稿的 podcast 封面與成片、
publish/ 有章節檔，還沒有合照、沒有方形封面、沒有 repurpose/images/。
"""

from __future__ import annotations

import importlib
import io
import json
import os
import zipfile
from pathlib import Path
from urllib.parse import quote

import pytest
from fastapi.testclient import TestClient
from PIL import Image as PILImage

from thousand_sunny import social_post_images as spi

EP = "20261128 毛巾"


def _image_bytes(fmt: str = "JPEG", size: tuple[int, int] = (64, 48), exif=None) -> bytes:
    buffer = io.BytesIO()
    kwargs = {"exif": exif} if exif is not None else {}
    PILImage.new("RGB", size, (200, 120, 60)).save(buffer, fmt, **kwargs)
    return buffer.getvalue()


def _put(path: Path, data: bytes, mtime: int | None = None) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    if mtime is not None:
        os.utime(path, (mtime, mtime))
    return path


@pytest.fixture
def episode(tmp_path: Path) -> Path:
    d = tmp_path / "Footages" / EP
    _put(d / "final" / "cover-full.png", _image_bytes("PNG", (1280, 720)))
    _put(d / "repurpose" / "fb.md", "EP??｜毛巾：標題\n".encode())
    return d


def _ids(gallery: spi.Gallery, selected: bool | None = None) -> list[str]:
    return [i.id for i in gallery.images if selected is None or i.selected is selected]


# ── 資料層 ───────────────────────────────────────────────────────────────────


class TestGallery:
    def test_podcast_cover_is_there_and_picked_until_he_chooses(self, episode):
        g = spi.gallery(episode)
        (cover,) = g.images
        assert (cover.id, cover.kind, cover.label, cover.meta) == (
            spi.PODCAST_ID,
            "podcast",
            "podcast 封面",
            "1280×720",
        )
        assert cover.selected and not cover.removable
        # 只是看，不該往集數資料夾寫東西
        assert not (episode / spi.STATE_PATH).exists() and not (episode / spi.IMAGES_DIR).exists()

    def test_square_cover_shows_up_once_rendered(self, episode):
        assert spi.SQUARE_ID not in _ids(spi.gallery(episode))
        _put(episode / "social-cover" / "cover.png", _image_bytes("PNG", (1080, 1080)))
        square = spi.gallery(episode).find(spi.SQUARE_ID)
        assert square.kind == "square" and square.meta == "1080×1080" and not square.selected

    def test_folder_files_are_listed_oldest_first_and_shots_show_their_time(self, episode):
        folder = episode / spi.IMAGES_DIR
        _put(folder / "合照.jpg", _image_bytes(), mtime=2000)
        _put(folder / "shot-1048s.jpg", _image_bytes(), mtime=1000)
        _put(folder / "shot-3593s-2.jpg", _image_bytes(), mtime=3000)
        files = [i for i in spi.gallery(episode).images if i.removable]
        assert [(i.kind, i.label, i.meta) for i in files] == [
            ("shot", "截圖", "17:28"),
            ("photo", "合照", "合照.jpg"),
            ("shot", "截圖", "59:53"),
        ]

    def test_files_it_cannot_show_are_named_not_hidden(self, episode):
        folder = episode / spi.IMAGES_DIR
        _put(folder / "ok.png", _image_bytes("PNG"))
        _put(folder / "IMG_0001.HEIC", b"not really heic")
        _put(folder / "壞掉.jpg", b"\xff\xd8 broken")
        _put(folder / ".DS_Store", b"x")
        _put(folder / ".removed" / "old.jpg", _image_bytes())
        g = spi.gallery(episode)
        assert _ids(g) == [spi.PODCAST_ID, "file:ok.png"]
        assert sorted(g.unsupported) == ["IMG_0001.HEIC", "壞掉.jpg"]

    def test_phone_photo_reports_its_upright_size(self, episode):
        exif = PILImage.Exif()
        exif[0x0112] = 6  # 手機直拍：檔案是橫的，要轉 90 度看
        _put(episode / spi.IMAGES_DIR / "直拍.jpg", _image_bytes(size=(80, 60), exif=exif))
        photo = spi.gallery(episode).find("file:直拍.jpg")
        assert (photo.width, photo.height) == (60, 80)


class TestOwnPhotos:
    """合照：他另外拍、自己放進集數資料夾的照片（修修 2026-12-20）。只認最上層。"""

    def test_photos_at_the_top_of_the_episode_folder_show_up_unpicked(self, episode):
        _put(episode / "合照2.JPG", _image_bytes(size=(4032, 3024)), mtime=2000)
        _put(episode / "合照.jpg", _image_bytes(), mtime=1000)
        g = spi.gallery(episode)
        photos = [i for i in g.images if i.id.startswith(spi.PHOTO_PREFIX)]
        assert [(i.id, i.kind, i.label, i.meta) for i in photos] == [
            ("photo:合照.jpg", "photo", "合照", "合照.jpg"),
            ("photo:合照2.JPG", "photo", "合照", "合照2.JPG"),
        ]
        assert not any(i.selected or i.removable for i in photos)
        assert not (episode / spi.IMAGES_DIR).exists()

    def test_only_the_top_level_and_only_what_he_put_there(self, episode):
        """毛巾那集的樣子：最上層是影片、聲音、json；圖都在流程自己產的子資料夾裡。"""
        _put(episode / "C5512.MP4", b"video")
        _put(episode / "normalized.wav", b"audio")
        _put(episode / "prep_manifest.json", b"{}")
        _put(episode / "_wide-zoom-compare.jpg", _image_bytes())
        _put(episode / ".thumb.jpg", _image_bytes())
        for rel in ("packaging/pkg-full-1.png", "refs/來賓官網.jpg", "intro-outro/sheet.jpg"):
            _put(episode / rel, _image_bytes("PNG"))
        g = spi.gallery(episode)
        assert _ids(g) == [spi.PODCAST_ID] and g.unsupported == ()

    def test_phone_original_it_cannot_show_is_named(self, episode):
        _put(episode / "IMG_4821.HEIC", b"not really heic")
        _put(episode / "壞掉.jpg", b"\xff\xd8 broken")
        g = spi.gallery(episode)
        assert _ids(g) == [spi.PODCAST_ID]
        assert sorted(g.unsupported) == ["IMG_4821.HEIC", "壞掉.jpg"]

    def test_it_can_be_picked_and_downloaded_but_not_removed(self, episode):
        data = _image_bytes()
        _put(episode / "合照.jpg", data)
        g = spi.save_selection(episode, ["photo:合照.jpg", spi.PODCAST_ID])
        assert _ids(g, True) == ["photo:合照.jpg", spi.PODCAST_ID]
        with zipfile.ZipFile(io.BytesIO(spi.zip_selected(episode))) as archive:
            assert archive.namelist() == ["01-合照.jpg", "02-podcast-cover.png"]
        with pytest.raises(spi.ImageError):
            spi.remove_image(episode, "photo:合照.jpg")
        assert (episode / "合照.jpg").read_bytes() == data


class TestGuestPhotos:
    """來賓的照片：圖下面寫「來賓」和配的是哪個重點（洪元建那集，修修 2026-12-25）。"""

    def _notes(self, episode: Path, payload) -> None:
        _put(episode / spi.NOTES_PATH, json.dumps(payload).encode())

    def test_note_says_whose_photo_and_which_point(self, episode):
        _put(episode / spi.IMAGES_DIR / "來賓-2-自費做的公仔.jpg", _image_bytes(), mtime=1000)
        _put(episode / spi.IMAGES_DIR / "合照.jpg", _image_bytes(), mtime=2000)
        _put(episode / "來賓寄來的.jpg", _image_bytes())
        self._notes(
            episode,
            {
                "來賓-2-自費做的公仔.jpg": {"label": "來賓", "note": "重點 2：自費開模做的公仔"},
                "來賓寄來的.jpg": {"label": "來賓", "note": "重點 4：工作桌"},
            },
        )
        g = spi.gallery(episode)
        assert [(i.id, i.label, i.meta) for i in g.images if i.kind == "photo"] == [
            ("photo:來賓寄來的.jpg", "來賓", "重點 4：工作桌"),
            ("file:來賓-2-自費做的公仔.jpg", "來賓", "重點 2：自費開模做的公仔"),
            ("file:合照.jpg", "合照", "合照.jpg"),
        ]
        assert _ids(g, True) == [spi.PODCAST_ID] and g.unsupported == ()

    @pytest.mark.parametrize("raw", [b"{broken", b"[]", b'{"a.jpg": "x"}', b'{"a.jpg": {}}'])
    def test_bad_notes_still_show_the_photo(self, episode, raw):
        _put(episode / spi.IMAGES_DIR / "a.jpg", _image_bytes())
        _put(episode / spi.NOTES_PATH, raw)
        (photo,) = [i for i in spi.gallery(episode).images if i.kind == "photo"]
        assert (photo.label, photo.meta) == ("合照", "a.jpg")


def _frame(episode: Path, role: str, emotion: str) -> dict:
    """封面那條線留下的一筆表情格：去背前的整張畫面在 packaging/_work/frames/ 底下。"""
    rel = f"packaging/_work/frames/{role}_w01/{emotion}.png"
    _put(episode / rel, _image_bytes("PNG", (1920, 1080)))
    return {"role": role, "emotion": emotion, "source_frame": rel}


def _manifest(episode: Path, payload) -> None:
    _put(episode / spi.CUTOUTS_MANIFEST, json.dumps(payload).encode())


class TestFrames:
    """修修與來賓的全圖：照 2026-12-04 毛巾那集的 cutouts_manifest.json，每人六種表情各一格。"""

    EMOTIONS = ("serious", "surprised", "excited", "laughing", "thoughtful", "explaining")

    def test_three_each_natural_ones_first_and_none_picked(self, episode):
        records = [_frame(episode, role, e) for role in ("guest", "host") for e in self.EMOTIONS]
        _manifest(episode, {"records": records})
        g = spi.gallery(episode)
        frames = [i for i in g.images if i.kind == "frame"]
        assert [(i.id, i.label, i.meta) for i in frames] == [
            ("frame:host:laughing", "修修", "1920×1080"),
            ("frame:host:explaining", "修修", "1920×1080"),
            ("frame:host:excited", "修修", "1920×1080"),
            ("frame:guest:laughing", "來賓", "1920×1080"),
            ("frame:guest:explaining", "來賓", "1920×1080"),
            ("frame:guest:excited", "來賓", "1920×1080"),
        ]
        assert not any(i.selected or i.removable for i in frames)
        assert _ids(g, True) == [spi.PODCAST_ID]
        # 指過去而已，不複製、不往集數資料夾寫東西
        assert not (episode / spi.IMAGES_DIR).exists() and not (episode / spi.STATE_PATH).exists()

    def test_fewer_picks_means_fewer_candidates(self, episode):
        _manifest(
            episode,
            {
                "records": [
                    _frame(episode, "guest", "serious"),
                    _frame(episode, "guest", "surprised"),
                ]
            },
        )
        assert _ids(spi.gallery(episode)) == [
            spi.PODCAST_ID,
            "frame:guest:surprised",
            "frame:guest:serious",
        ]

    @pytest.mark.parametrize("payload", [None, "not json", [], {"records": "x"}, {"records": []}])
    def test_no_usable_manifest_means_none(self, episode, payload):
        if payload == "not json":
            _put(episode / spi.CUTOUTS_MANIFEST, b"{ not json")
        elif payload is not None:
            _manifest(episode, payload)
        assert _ids(spi.gallery(episode)) == [spi.PODCAST_ID]

    def test_manifest_cannot_point_outside_the_episode_or_at_non_images(self, episode, tmp_path):
        outside = _put(tmp_path / "secret.png", _image_bytes("PNG"))
        _put(episode / "notes.txt", b"x")
        good = _frame(episode, "host", "serious")
        _manifest(
            episode,
            {
                "records": [
                    {"role": "host", "emotion": "laughing", "source_frame": "../../secret.png"},
                    {"role": "host", "emotion": "explaining", "source_frame": str(outside)},
                    {"role": "host", "emotion": "excited", "source_frame": "notes.txt"},
                    {"role": "host", "emotion": "thoughtful", "source_frame": "packaging/gone.png"},
                    {"role": "host", "emotion": "grinning", "source_frame": good["source_frame"]},
                    {"role": "crew", "emotion": "laughing", "source_frame": good["source_frame"]},
                    {"role": "host", "emotion": "surprised"},
                    "junk",
                    good,
                ]
            },
        )
        assert _ids(spi.gallery(episode)) == [spi.PODCAST_ID, "frame:host:serious"]

    def test_frames_can_be_picked_and_download_under_readable_names(self, episode):
        _manifest(
            episode,
            {
                "records": [
                    _frame(episode, "host", "laughing"),
                    _frame(episode, "guest", "laughing"),
                ]
            },
        )
        g = spi.save_selection(episode, ["frame:guest:laughing", "frame:host:laughing"])
        assert _ids(g, True) == ["frame:guest:laughing", "frame:host:laughing"]
        with zipfile.ZipFile(io.BytesIO(spi.zip_selected(episode))) as archive:
            assert archive.namelist() == ["01-guest-laughing.png", "02-host-laughing.png"]
        with pytest.raises(spi.ImageError):
            spi.remove_image(episode, "frame:host:laughing")
        assert (episode / "packaging/_work/frames/host_w01/laughing.png").is_file()


class TestSelection:
    @pytest.fixture
    def stocked(self, episode) -> Path:
        _put(episode / spi.IMAGES_DIR / "a.jpg", _image_bytes(), mtime=1000)
        _put(episode / spi.IMAGES_DIR / "b.jpg", _image_bytes(), mtime=2000)
        return episode

    def test_order_is_the_posting_order_and_the_rest_follow(self, stocked):
        g = spi.save_selection(stocked, ["file:b.jpg", spi.PODCAST_ID])
        assert _ids(g, True) == ["file:b.jpg", spi.PODCAST_ID]
        assert _ids(g) == ["file:b.jpg", spi.PODCAST_ID, "file:a.jpg"]
        assert json.loads((stocked / spi.STATE_PATH).read_text(encoding="utf-8")) == {
            "selected": ["file:b.jpg", spi.PODCAST_ID]
        }

    def test_choosing_nothing_is_remembered(self, stocked):
        # 他把 podcast 封面取消之後，不可以下次開頁又自己勾回來
        assert _ids(spi.save_selection(stocked, []), True) == []
        assert _ids(spi.gallery(stocked), True) == []

    def test_unknown_id_is_refused_and_nothing_is_saved(self, stocked):
        with pytest.raises(spi.ImageError):
            spi.save_selection(stocked, [spi.PODCAST_ID, "file:沒有這張.jpg"])
        assert not (stocked / spi.STATE_PATH).exists()

    def test_repeated_id_counts_once(self, stocked):
        g = spi.save_selection(stocked, ["file:a.jpg", "file:a.jpg", spi.PODCAST_ID])
        assert _ids(g, True) == ["file:a.jpg", spi.PODCAST_ID]

    def test_a_picked_file_taken_out_of_the_folder_just_drops_out(self, stocked):
        spi.save_selection(stocked, ["file:a.jpg", "file:b.jpg"])
        (stocked / spi.IMAGES_DIR / "a.jpg").unlink()
        assert _ids(spi.gallery(stocked), True) == ["file:b.jpg"]

    def test_unreadable_state_falls_back_to_the_default(self, stocked):
        _put(stocked / spi.STATE_PATH, b"{not json")
        assert _ids(spi.gallery(stocked), True) == [spi.PODCAST_ID]


class TestAdd:
    def test_photo_keeps_its_name_and_lands_unpicked(self, episode):
        data = _image_bytes()
        image = spi.add_image(episode, "我跟毛巾.jpg", data)
        assert (image.id, image.kind, image.selected) == ("file:我跟毛巾.jpg", "photo", False)
        assert (episode / spi.IMAGES_DIR / "我跟毛巾.jpg").read_bytes() == data

    def test_same_name_twice_gets_a_number(self, episode):
        spi.add_image(episode, "a.jpg", _image_bytes())
        assert spi.add_image(episode, "a.jpg", _image_bytes()).filename == "a-2.jpg"

    def test_extension_follows_what_the_file_really_is(self, episode):
        assert spi.add_image(episode, "截圖.jpg", _image_bytes("PNG")).filename == "截圖.png"
        assert spi.add_image(episode, "x.JPEG", _image_bytes("WEBP")).filename == "x.webp"

    def test_path_in_the_name_cannot_escape_the_folder(self, episode):
        image = spi.add_image(episode, "..\\..\\final/cover-full.png", _image_bytes("PNG"))
        assert image.path.parent == episode / spi.IMAGES_DIR and image.filename == "cover-full.png"
        assert spi.add_image(episode, "///", _image_bytes()).filename == "image.jpg"

    def test_shot_is_named_by_its_second(self, episode):
        first = spi.add_image(episode, "shot.jpg", _image_bytes(), shot_at=1048.73)
        again = spi.add_image(episode, "shot.jpg", _image_bytes(), shot_at=1048.2)
        assert (first.filename, first.kind, first.meta) == ("shot-1048s.jpg", "shot", "17:28")
        assert again.filename == "shot-1048s-2.jpg" and again.meta == "17:28"

    @pytest.mark.parametrize(
        ("name", "data", "said"),
        [
            ("空的.jpg", b"", "空的"),
            ("筆記.txt", b"hello", "不是看得懂的圖檔"),
            ("IMG_0001.HEIC", b"\x00\x00\x00\x18ftypheic", "HEIC"),
            ("動圖.gif", _image_bytes("GIF"), "只收 JPG、PNG、WebP"),
        ],
    )
    def test_refuses_what_it_cannot_use_and_says_why(self, episode, name, data, said):
        with pytest.raises(spi.ImageError, match=said):
            spi.add_image(episode, name, data)
        assert not (episode / spi.IMAGES_DIR).exists() or not any(
            (episode / spi.IMAGES_DIR).iterdir()
        )

    def test_refuses_oversized_and_out_of_range(self, episode, monkeypatch):
        monkeypatch.setattr(spi, "MAX_BYTES", 100)
        with pytest.raises(spi.ImageError, match="超過"):
            spi.add_image(episode, "大.jpg", _image_bytes(size=(400, 400)))
        monkeypatch.setattr(spi, "MAX_BYTES", 10**7)
        with pytest.raises(spi.ImageError, match="時間點"):
            spi.add_image(episode, "shot.jpg", _image_bytes(), shot_at=-1)


class TestRemove:
    def test_file_is_set_aside_not_deleted_and_leaves_the_selection(self, episode):
        data = _image_bytes()
        spi.add_image(episode, "a.jpg", data)
        spi.save_selection(episode, ["file:a.jpg", spi.PODCAST_ID])
        g = spi.remove_image(episode, "file:a.jpg")
        assert _ids(g) == [spi.PODCAST_ID] and _ids(g, True) == [spi.PODCAST_ID]
        assert (episode / spi.REMOVED_DIR / "a.jpg").read_bytes() == data

    def test_removing_before_any_choice_keeps_the_default(self, episode):
        spi.add_image(episode, "a.jpg", _image_bytes())
        assert _ids(spi.remove_image(episode, "file:a.jpg"), True) == [spi.PODCAST_ID]
        assert not (episode / spi.STATE_PATH).exists()

    def test_covers_cannot_be_removed_from_here(self, episode):
        for image_id in (spi.PODCAST_ID, "file:沒有.jpg"):
            with pytest.raises(spi.ImageError):
                spi.remove_image(episode, image_id)
        assert (episode / spi.PODCAST_COVER).is_file()


class TestOutputs:
    def test_zip_holds_the_picked_ones_numbered_in_order(self, episode):
        spi.add_image(episode, "合照.jpg", _image_bytes())
        spi.add_image(episode, "沒選.jpg", _image_bytes())
        spi.save_selection(episode, ["file:合照.jpg", spi.PODCAST_ID])
        with zipfile.ZipFile(io.BytesIO(spi.zip_selected(episode))) as archive:
            assert archive.namelist() == ["01-合照.jpg", "02-podcast-cover.png"]
            assert (
                archive.read("02-podcast-cover.png") == (episode / spi.PODCAST_COVER).read_bytes()
            )

    def test_zip_of_nothing_is_an_error(self, episode):
        spi.save_selection(episode, [])
        with pytest.raises(spi.ImageError):
            spi.zip_selected(episode)

    def test_thumbnail_fits_the_box_and_stands_upright(self, episode, tmp_path, monkeypatch):
        monkeypatch.setattr(spi, "_THUMB_CACHE", tmp_path / "thumbs")
        exif = PILImage.Exif()
        exif[0x0112] = 6
        _put(episode / spi.IMAGES_DIR / "直拍.jpg", _image_bytes(size=(1600, 1200), exif=exif))
        out = spi.thumbnail(spi.gallery(episode).find("file:直拍.jpg"))
        with PILImage.open(out) as im:
            assert im.format == "JPEG" and im.height == 360 and im.width == 270
        assert spi.thumbnail(spi.gallery(episode).find("file:直拍.jpg")) == out

    def test_timecode(self):
        assert [spi.timecode(t) for t in (0, 59.9, 1048, 3593, 4262.03)] == [
            "0:00",
            "0:59",
            "17:28",
            "59:53",
            "1:11:02",
        ]


class TestVideoAndChapters:
    def test_final_cut_is_offered_as_the_subtitled_source(self, episode):
        assert spi.video_sources(episode) == {}
        final = _put(episode / "final" / f"{EP}.mp4", b"video")
        assert spi.video_sources(episode) == {"subs": final}

    def test_released_master_is_offered_as_the_clean_source(self, episode):
        master = _put(episode / "editorial-master" / "v1" / "master.mp4", b"video")
        # 只有影片、沒有 receipt：做到一半留下來的，不拿來用
        assert spi.video_sources(episode) == {}
        _put(episode / "editorial-master" / "v1" / "EDITORIAL-MASTER.json", b"{}")
        assert spi.video_sources(episode) == {"clean": master}

    def test_listing_sources_does_not_read_the_video(self, episode, monkeypatch):
        # Editorial Master 的正式驗證會把整支 master 算一次雜湊（8 GB 約 6 秒）；
        # 播放器每拖一下就來要一次檔案，這條路不能走到那裡
        import agents.brook.script_video.editorial_master as em

        def never(*_args, **_kwargs):
            raise AssertionError("不該驗證 Editorial Master")

        monkeypatch.setattr(em, "verify_editorial_master", never)
        monkeypatch.setattr(em, "_sha256_file", never)
        _put(episode / "editorial-master" / "v1" / "master.mp4", b"video")
        _put(episode / "editorial-master" / "v1" / "EDITORIAL-MASTER.json", b"{}")
        assert sorted(spi.video_sources(episode)) == ["clean"]

    def test_chapters_come_from_the_publish_folder(self, episode):
        assert spi.chapters(episode) == []
        rows = [
            {"t0": 0.0, "title": "節目開場"},
            {"t0": 125.2, "title": " 從台北搬回台南 "},
            {"t0": "x", "title": "壞的一列"},
            {"title": "沒有時間"},
        ]
        _put(
            episode / "publish" / "chapters-draft.full.json",
            json.dumps({"chapters": rows}).encode(),
        )
        assert spi.chapters(episode) == [
            {"t": 0.0, "title": "節目開場", "at": "0:00"},
            {"t": 125.2, "title": "從台北搬回台南", "at": "2:05"},
        ]
        # 定稿的章節檔在的話用它
        _put(
            episode / "publish" / "chapters" / "full.json",
            json.dumps({"chapters": [{"t0": 3.0, "title": "定稿"}]}).encode(),
        )
        assert [c["title"] for c in spi.chapters(episode)] == ["定稿"]

    def test_garbage_chapter_file_means_no_chapters(self, episode):
        _put(episode / "publish" / "chapters" / "full.json", b"[1, 2")
        assert spi.chapters(episode) == []


# ── 路由 ─────────────────────────────────────────────────────────────────────


def _app(monkeypatch, tmp_path, *, password: bool = False):
    if password:
        monkeypatch.setenv("WEB_PASSWORD", "pw")
        monkeypatch.setenv("WEB_SECRET", "secret")
        monkeypatch.delenv("NAKAMA_DEV_AUTH_BYPASS", raising=False)
    else:
        monkeypatch.delenv("WEB_PASSWORD", raising=False)
        monkeypatch.delenv("WEB_SECRET", raising=False)
    monkeypatch.setenv("DISABLE_ROBIN", "1")
    monkeypatch.setenv("NAKAMA_CAROUSEL_AUTORUN", "0")
    monkeypatch.setenv("VAULT_PATH", str(tmp_path / "vault"))
    monkeypatch.setenv("PODCAST_EPISODES_ROOT", str(tmp_path / "Footages"))
    monkeypatch.setenv("NAKAMA_DOC_INDEX_DB_PATH", str(tmp_path / "doc_index.db"))

    import thousand_sunny.app as app_module
    import thousand_sunny.auth as auth_module
    import thousand_sunny.routers.social_post_review as page_module

    importlib.reload(auth_module)
    importlib.reload(page_module)
    importlib.reload(app_module)
    return TestClient(app_module.app, follow_redirects=False)


@pytest.fixture
def client(monkeypatch, tmp_path):
    monkeypatch.setattr(spi, "_THUMB_CACHE", tmp_path / "thumbs")
    return _app(monkeypatch, tmp_path)


def _url(tail: str = "", episode: str = EP) -> str:
    return f"/bridge/social-post/{quote(episode, safe='')}{tail}"


def _boot(html: str) -> dict:
    start = html.index("data-spi-boot>") + len("data-spi-boot>")
    return json.loads(html[start : html.index("</script>", start)])


def _upload(client, files: list[tuple[str, bytes]], **data):
    return client.post(
        _url("/images/upload"),
        files=[("files", (name, payload, "application/octet-stream")) for name, payload in files],
        data=data,
    )


class TestPage:
    def test_page_carries_what_the_image_area_needs(self, client, episode):
        _put(
            episode / "publish" / "chapters" / "full.json",
            json.dumps({"chapters": [{"t0": 0, "title": "開場"}]}).encode(),
        )
        _put(episode / "final" / f"{EP}.mp4", b"video")
        html = client.get(_url()).text
        boot = _boot(html)
        assert boot["base"] == _url()
        assert boot["coverHref"] == f"/bridge/social-cover/{quote(EP, safe='')}"
        assert [i["id"] for i in boot["gallery"]["images"]] == [spi.PODCAST_ID]
        assert boot["video"] == ["subs"] and boot["chapters"][0]["title"] == "開場"
        assert "bridge-social-post-images.js" in html
        # 圖片排在方向前面，編號跟著順延
        assert html.index("[ 001 ]</span> 圖片") < html.index("[ 002 ]</span> 方向")

    def test_text_in_the_data_cannot_break_out_of_the_page_script(self, client, episode):
        # 章節標題是別的程式寫的字，原樣塞進頁面裡的 JSON；裡面有 </script> 也不能把頁面切斷
        title = "</script><b>壞章節</b><!--"
        _put(
            episode / "publish" / "chapters" / "full.json",
            json.dumps({"chapters": [{"t0": 0, "title": title}]}).encode(),
        )
        html = client.get(_url()).text
        assert _boot(html)["chapters"][0]["title"] == title
        assert "<b>壞章節" not in html.replace(r"<\/", "</").split("data-spi-boot>")[0]
        assert html.count("</script>") == html.count("<script")

    def test_page_still_opens_when_the_image_area_blows_up(self, client, episode, monkeypatch):
        def boom(_episode_dir):
            raise RuntimeError("boom")

        monkeypatch.setattr(spi, "gallery", boom)
        r = client.get(_url())
        assert r.status_code == 200 and "data-spi-boot" not in r.text
        assert "[ 001 ]</span> 方向" in r.text and "毛巾：標題" in r.text


class TestImageRoutes:
    def test_list(self, client, episode):
        body = client.get(_url("/images")).json()
        assert body["unsupported"] == []
        assert body["images"] == [
            {
                "id": spi.PODCAST_ID,
                "kind": "podcast",
                "label": "podcast 封面",
                "meta": "1280×720",
                "w": 1280,
                "h": 720,
                "v": int((episode / spi.PODCAST_COVER).stat().st_mtime),
                "removable": False,
                "selected": True,
            }
        ]

    def test_upload_takes_the_good_ones_and_names_the_bad(self, client, episode):
        r = _upload(client, [("合照.jpg", _image_bytes()), ("筆記.txt", b"hello")])
        body = r.json()
        assert r.status_code == 200 and body["added"] == ["file:合照.jpg"]
        assert len(body["errors"]) == 1 and "筆記.txt" in body["errors"][0]
        assert [i["id"] for i in body["images"]] == [spi.PODCAST_ID, "file:合照.jpg"]

    def test_upload_with_nothing_usable_is_a_400_that_still_lists(self, client, episode):
        r = _upload(client, [("筆記.txt", b"hello")])
        assert r.status_code == 400 and r.json()["added"] == []
        assert [i["id"] for i in r.json()["images"]] == [spi.PODCAST_ID]

    def test_shot_upload(self, client, episode):
        body = _upload(client, [("shot.jpg", _image_bytes())], shot_at="3593.4").json()
        assert body["added"] == ["file:shot-3593s.jpg"]
        assert body["images"][-1]["kind"] == "shot" and body["images"][-1]["meta"] == "59:53"

    def test_select_then_remove(self, client, episode):
        _upload(client, [("a.jpg", _image_bytes())])
        r = client.post(_url("/images/select"), json={"selected": ["file:a.jpg", spi.PODCAST_ID]})
        assert [i["id"] for i in r.json()["images"] if i["selected"]] == [
            "file:a.jpg",
            spi.PODCAST_ID,
        ]
        r = client.post(_url("/images/remove"), json={"id": "file:a.jpg"})
        assert r.status_code == 200 and [i["id"] for i in r.json()["images"]] == [spi.PODCAST_ID]
        assert (episode / spi.REMOVED_DIR / "a.jpg").is_file()

    def test_refused_change_says_why_and_returns_the_real_list(self, client, episode):
        r = client.post(_url("/images/select"), json={"selected": ["file:沒有.jpg"]})
        assert r.status_code == 409 and r.json()["errors"]
        assert [i["id"] for i in r.json()["images"]] == [spi.PODCAST_ID]
        r = client.post(_url("/images/remove"), json={"id": spi.PODCAST_ID})
        assert r.status_code == 409 and (episode / spi.PODCAST_COVER).is_file()

    @pytest.mark.parametrize(
        ("tail", "body"),
        [
            ("/images/select", {"selected": "podcast-cover"}),
            ("/images/select", {"selected": [1, 2]}),
            ("/images/select", ["podcast-cover"]),
            ("/images/remove", {}),
        ],
    )
    def test_malformed_body_is_a_400(self, client, episode, tail, body):
        assert client.post(_url(tail), json=body).status_code == 400
        assert not (episode / spi.STATE_PATH).exists()

    def test_file_thumb_and_download(self, client, episode):
        cover = (episode / spi.PODCAST_COVER).read_bytes()
        r = client.get(_url("/images/file"), params={"id": spi.PODCAST_ID})
        assert r.content == cover and r.headers["content-type"] == "image/png"
        assert "content-disposition" not in r.headers
        r = client.get(_url("/images/file"), params={"id": spi.PODCAST_ID, "thumb": 1})
        assert r.headers["content-type"] == "image/jpeg"
        with PILImage.open(io.BytesIO(r.content)) as im:
            assert im.size == (640, 360)
        r = client.get(_url("/images/file"), params={"id": spi.PODCAST_ID, "download": 1})
        assert "podcast-cover.png" in r.headers["content-disposition"]
        for bad in ("file:沒有.jpg", "file:../../final/cover-full.png", "nope"):
            assert client.get(_url("/images/file"), params={"id": bad}).status_code == 404

    def test_frames_reach_the_page_and_are_served(self, client, episode):
        _manifest(episode, {"records": [_frame(episode, "guest", "laughing")]})
        boot = _boot(client.get(_url()).text)
        assert [(i["id"], i["label"]) for i in boot["gallery"]["images"]] == [
            (spi.PODCAST_ID, "podcast 封面"),
            ("frame:guest:laughing", "來賓"),
        ]
        r = client.get(_url("/images/file"), params={"id": "frame:guest:laughing", "download": 1})
        assert r.headers["content-type"] == "image/png"
        assert "guest-laughing.png" in r.headers["content-disposition"]
        r = client.get(_url("/images/file"), params={"id": "frame:guest:laughing", "thumb": 1})
        assert r.headers["content-type"] == "image/jpeg"
        assert client.get(_url("/images/file"), params={"id": "frame:host:x"}).status_code == 404

    def test_zip_download(self, client, episode):
        _upload(client, [("合照.jpg", _image_bytes())])
        client.post(_url("/images/select"), json={"selected": ["file:合照.jpg", spi.PODCAST_ID]})
        r = client.get(_url("/images/download"))
        assert r.headers["content-type"] == "application/zip"
        assert quote(f"{EP}-fb-images.zip", safe="") in r.headers["content-disposition"]
        with zipfile.ZipFile(io.BytesIO(r.content)) as archive:
            assert archive.namelist() == ["01-合照.jpg", "02-podcast-cover.png"]
        client.post(_url("/images/select"), json={"selected": []})
        assert client.get(_url("/images/download")).status_code == 409

    def test_video_is_served_in_ranges(self, client, episode):
        assert client.get(_url("/video"), params={"src": "subs"}).status_code == 404
        _put(episode / "final" / f"{EP}.mp4", b"0123456789")
        assert client.get(_url("/video")).status_code == 404  # 這集沒有 Editorial Master
        r = client.get(_url("/video"), params={"src": "subs"}, headers={"Range": "bytes=2-5"})
        assert r.status_code == 206 and r.content == b"2345"
        assert r.headers["content-type"] == "video/mp4"

    def test_unknown_episode_is_a_404(self, client, episode):
        ghost = "20990101 沒有"
        assert client.get(_url("/images", ghost)).status_code == 404
        assert client.post(_url("/images/select", ghost), json={"selected": []}).status_code == 404
        assert client.get(_url("/video", ghost)).status_code == 404

    def test_everything_needs_login_when_a_password_is_set(self, monkeypatch, tmp_path, episode):
        locked = _app(monkeypatch, tmp_path, password=True)
        for tail in ("/images", "/images/file?id=podcast-cover", "/images/download", "/video"):
            assert locked.get(_url(tail)).status_code == 401
        payload = [("files", ("a.jpg", _image_bytes(), "image/jpeg"))]
        assert locked.post(_url("/images/upload"), files=payload).status_code == 401
        assert locked.post(_url("/images/select"), json={"selected": []}).status_code == 401
        assert locked.post(_url("/images/remove"), json={"id": "x"}).status_code == 401
        assert not (episode / spi.IMAGES_DIR).exists() and not (episode / spi.STATE_PATH).exists()
        # 還原成沒密碼的模組狀態，不影響後面的測試
        monkeypatch.delenv("WEB_PASSWORD")
        monkeypatch.delenv("WEB_SECRET")
        _app(monkeypatch, tmp_path)
