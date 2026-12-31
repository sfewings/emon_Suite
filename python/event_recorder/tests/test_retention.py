"""TR-15: old recordings cleaned up.

Run in the dev container (dev/README.md):
    python -m pytest event_recorder/tests/test_retention.py
"""

from datetime import datetime, timedelta

import pytest

from event_recorder.models import (Artefacts, Database, ExportType, ImageType, PostState,
                                   RecordingStatus)
from event_recorder.recording_service import RecordingError, RecordingService

NOW = datetime(2026, 12, 31, 1, 0)


@pytest.fixture
def db(tmp_path):
    return Database(str(tmp_path / "rec.db"))


@pytest.fixture
def service(db, tmp_path, monkeypatch):
    monkeypatch.setattr(RecordingService, "ARCHIVE_PAUSE_SECONDS", 0)
    return RecordingService(db, plots_dir=str(tmp_path / "plots"),
                            uploads_dir=str(tmp_path / "uploads"))


def _recording(db, service, days_ago, rows=25, published=False, photo=True,
               status=RecordingStatus.STOPPED, artefacts=Artefacts.FRESH):
    """A recording that ended `days_ago`, with data, a plot, exports and a photo."""
    rid = db.create_recording(f"sail {days_ago}")
    end = NOW - timedelta(days=days_ago)
    db.update_recording(rid, status=status, artefacts=artefacts,
                        start_time=end - timedelta(hours=2), end_time=end)
    db.add_messages_batch([(rid, end - timedelta(seconds=i), "emon/gps/0/speed", str(i))
                           for i in range(rows)])
    plots = service.plots_dir / str(rid)
    plots.mkdir(parents=True)
    (plots / "battery.png").write_bytes(b"png")
    (plots / "track.gpx").write_text("gpx")
    db.add_image(rid, str(plots / "battery.png"), ImageType.PLOT)
    db.add_export(rid, ExportType.GPX, str(plots / "track.gpx"))
    if photo:
        uploads = service.uploads_dir / str(rid)
        uploads.mkdir(parents=True)
        (uploads / "crew.jpg").write_bytes(b"jpg")
        db.add_image(rid, str(uploads / "crew.jpg"), ImageType.USER_UPLOAD)
    if published:
        db.set_post_state(rid, PostState.PUBLISHED)
    return rid


def _due(service):
    return [r["id"] for r in service.archive_due(30, NOW)]


def test_what_is_due_is_stopped_and_ended_over_thirty_days_ago(db, service):
    old = _recording(db, service, 45)
    old_published = _recording(db, service, 31, published=True)
    _recording(db, service, 29)
    _recording(db, service, 60, status=RecordingStatus.ACTIVE)
    _recording(db, service, 60, artefacts=Artefacts.PROCESSING)
    publishing = _recording(db, service, 60)
    db.set_post_state(publishing, PostState.PUBLISHING)

    assert _due(service) == [old, old_published], "oldest first"


def test_an_unpublished_recording_keeps_its_photos_and_its_entry(db, service):
    rid = _recording(db, service, 45)
    db.recording_data_total(wait=True)

    assert service.clean_up_old(30, NOW) == [rid]

    recording = db.get_recording(rid)
    assert (recording["artefacts"], recording["stage"]) == (Artefacts.ARCHIVED, "archived")
    assert not db.has_recording_data(rid)
    assert db.recording_data_total() == 0
    assert not (service.plots_dir / str(rid)).exists()
    assert db.get_recording_exports(rid) == []
    assert [i["image_type"] for i in db.get_recording_images(rid)] == [ImageType.USER_UPLOAD]
    assert (service.uploads_dir / str(rid) / "crew.jpg").exists()
    assert _due(service) == [], "done, and not done again"


def test_a_published_recording_loses_its_photos_too_and_still_reads_published(db, service):
    rid = _recording(db, service, 45, published=True)

    service.clean_up_old(30, NOW)

    recording = db.get_recording(rid)
    assert (recording["artefacts"], recording["stage"]) == (Artefacts.ARCHIVED, "published")
    assert recording["post_state"] == PostState.PUBLISHED
    assert db.get_recording_images(rid) == []
    assert not (service.uploads_dir / str(rid)).exists()


def test_the_boats_daily_log_is_never_touched(db, service, tmp_path):
    rid = _recording(db, service, 45)
    log = tmp_path / "Input" / "20261101.TXT"
    log.parent.mkdir()
    log.write_text("raw")
    db.add_export(rid, ExportType.LOG, str(log))

    service.clean_up_old(30, NOW)

    assert log.read_text() == "raw"


def test_an_interrupted_clean_up_is_finished_next_time(db, service, monkeypatch):
    monkeypatch.setattr(RecordingService, "ARCHIVE_BATCH_ROWS", 10)
    rid = _recording(db, service, 45)
    asked = []

    def twice():
        asked.append(1)
        return len(asked) <= 2

    assert service.clean_up_old(30, NOW, should_continue=twice) == []
    assert db.get_recording(rid)["artefacts"] == Artefacts.ARCHIVED
    assert db.has_recording_data(rid) and _due(service) == [rid]

    assert service.clean_up_old(30, NOW) == [rid]
    assert not db.has_recording_data(rid)


def test_an_archived_recording_is_not_processed(db, service):
    rid = _recording(db, service, 45)
    service.clean_up_old(30, NOW)

    with pytest.raises(RecordingError) as refused:
        service.process(rid)
    assert refused.value.status == 409


def test_an_active_recording_cannot_be_cleaned_up(db, service):
    rid = _recording(db, service, 45, status=RecordingStatus.ACTIVE)
    with pytest.raises(RecordingError):
        service.archive(rid)
    assert db.has_recording_data(rid)


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-v"]))
