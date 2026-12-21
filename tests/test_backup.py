import json
import os
from pathlib import Path
from types import SimpleNamespace
import shutil
import time

import pytest

from kodi_manager import backup
from kodi_manager.pipeline import pipeline_backup


@pytest.fixture
def storage(tmp_path, monkeypatch):
    root = tmp_path / "backups"
    root.mkdir()
    live = tmp_path / "live"
    live.mkdir()
    monkeypatch.setattr(backup, "backup_root", lambda: str(root))
    monkeypatch.setattr(backup.time, "strftime", lambda *_: "20260101-120000")
    info = {"addon_id": "plugin.video.pov", "addon_data_path": str(live)}
    return root, live / "settings.xml", info


def test_same_second_snapshots_and_restore_keep_original_and_undo(storage):
    root, settings, info = storage
    settings.write_bytes(b"original")
    first = backup.create_backup(info)
    settings.write_bytes(b"second")
    second = backup.create_backup(info)
    assert first["backup_id"] != second["backup_id"]
    settings.write_bytes(b"before restore")
    result = backup.restore_backup(info, first["backup_id"])
    assert settings.read_bytes() == b"original"
    assert result["undo_backup_id"] not in (first["backup_id"], second["backup_id"])
    snapshots = root / info["addon_id"]
    assert (snapshots / first["backup_id"] / "addon_data/settings.xml").read_bytes() == b"original"
    assert (snapshots / second["backup_id"] / "addon_data/settings.xml").read_bytes() == b"second"
    backup.restore_backup(info, result["undo_backup_id"])
    assert settings.read_bytes() == b"before restore"


@pytest.mark.parametrize("operation", ["backup", "files", "stack", "pipeline", "restore", "stack_restore"])
def test_profile_switch_keeps_pruning_and_rollback_in_original_root(storage, tmp_path, monkeypatch, operation):
    import json
    root, settings, info = storage
    other = tmp_path / "other-profile-backups"
    preserved = []
    scope = {"files": "selected", "stack": "_stack", "pipeline": "pipeline"}.get(operation, info["addon_id"])
    index = SimpleNamespace(get=lambda aid: info if aid == info["addon_id"] else None)
    for name in ("20250101-120000-a", "20250102-120000-b"):
        folder = other / scope / name
        folder.mkdir(parents=True)
        (folder / "manifest.json").write_text(json.dumps({"backup_id": name}))
        preserved.append(folder)
    settings.write_bytes(b"snapshot")
    snapshot = backup.create_stack_backup([info]) if operation == "stack_restore" else backup.create_backup(info)
    settings.write_bytes(b"current")
    current = {"root": str(root), "switched": False}
    monkeypatch.setattr(backup, "backup_root", lambda: current["root"])
    monkeypatch.setattr(backup, "_retention", 1)
    original = backup._copy_file

    def switching(src, dst):
        original(src, dst)
        if not current["switched"] and (operation not in ("restore", "stack_restore") or dst == str(settings)):
            current.update(root=str(other), switched=True)
            if operation in ("restore", "stack_restore"):
                raise OSError("synthetic profile-switch failure")

    monkeypatch.setattr(backup, "_copy_file", switching)
    if operation in ("restore", "stack_restore"):
        with pytest.raises(OSError, match="profile-switch failure"):
            if operation == "restore":
                backup.restore_backup(info, snapshot["backup_id"])
            else:
                backup.restore_stack_backup(index, snapshot["backup_id"])
    else:
        {"backup": lambda: backup.create_backup(info),
         "files": lambda: backup.create_file_backup("selected", {"settings.xml": str(settings)}),
         "stack": lambda: backup.create_stack_backup([info]),
         "pipeline": lambda: pipeline_backup(index)}[operation]()
    assert current["switched"] and settings.read_bytes() == b"current"
    assert all(folder.exists() for folder in preserved)
    assert Path(backup._backup_path(scope)).parent == other  # A later request uses its own profile.


def test_stack_and_pipeline_snapshots_are_distinct_and_recoverable(storage):
    root, settings, info = storage
    index = SimpleNamespace(get=lambda aid: info if aid == info["addon_id"] else None)
    settings.write_bytes(b"original")
    stack = backup.create_stack_backup([info])
    pipeline = pipeline_backup(index)
    settings.write_bytes(b"changed")
    newer_stack = backup.create_stack_backup([info])
    newer_pipeline = pipeline_backup(index)
    assert stack["backup_id"] != newer_stack["backup_id"]
    assert pipeline["backup_id"] != newer_pipeline["backup_id"]
    assert (root / "pipeline" / pipeline["backup_id"] / info["addon_id"] / "settings.xml").read_bytes() == b"original"
    result = backup.restore_stack_backup(index, stack["backup_id"])
    assert settings.read_bytes() == b"original"
    backup.restore_backup(info, result["undo_backups"][info["addon_id"]])
    assert settings.read_bytes() == b"changed"


def test_existing_snapshot_directory_cannot_be_reused(storage, monkeypatch):
    root, settings, info = storage
    monkeypatch.setattr(backup.uuid, "uuid4", lambda: SimpleNamespace(hex="fixed"))
    settings.write_bytes(b"original")
    first = backup.create_backup(info)
    settings.write_bytes(b"changed")
    with pytest.raises(FileExistsError):
        backup.create_backup(info)
    original = Path(root, info["addon_id"], first["backup_id"], "addon_data/settings.xml")
    assert original.read_bytes() == b"original"


@pytest.mark.parametrize("kind", ["addon", "stack", "files", "pipeline"])
def test_failed_backup_preserves_last_complete_snapshot(storage, monkeypatch, kind):
    root, settings, info = storage
    monkeypatch.setattr(backup, "_retention", 1)
    index = SimpleNamespace(get=lambda aid: info if aid == info["addon_id"] else None)
    create = {
        "addon": lambda: backup.create_backup(info),
        "stack": lambda: backup.create_stack_backup([info]),
        "files": lambda: backup.create_file_backup("selected", {"settings.xml": str(settings)}),
        "pipeline": lambda: pipeline_backup(index),
    }[kind]
    settings.write_bytes(b"original")
    first = create()
    scope = {"addon": info["addon_id"], "stack": "_stack", "files": "selected", "pipeline": "pipeline"}[kind]
    snapshot = root / scope / first["backup_id"]
    original_copy = next(snapshot.rglob("settings.xml"))
    real_copy = backup.shutil.copy2
    monkeypatch.setattr(backup.shutil, "copy2", lambda *a, **kw: (_ for _ in ()).throw(OSError("disk full")))
    with pytest.raises(OSError, match="disk full"):
        create()
    assert original_copy.read_bytes() == b"original"
    monkeypatch.setattr(backup.shutil, "copy2", real_copy)
    # Incomplete attempts must not consume the retention allowance.
    monkeypatch.setattr(backup, "_retention", 2)
    create()
    assert original_copy.read_bytes() == b"original"
    assert len(backup.list_backups(scope)) == 2


@pytest.mark.parametrize("kind", ["addon", "stack", "files", "pipeline"])
def test_failed_backup_leaves_no_partial_snapshot_folder(storage, monkeypatch, kind):
    root, settings, info = storage
    index = SimpleNamespace(get=lambda aid: info if aid == info["addon_id"] else None)
    create = {
        "addon": lambda: backup.create_backup(info),
        "stack": lambda: backup.create_stack_backup([info]),
        "files": lambda: backup.create_file_backup("selected", {"settings.xml": str(settings)}),
        "pipeline": lambda: pipeline_backup(index),
    }[kind]
    scope = {"addon": info["addon_id"], "stack": "_stack", "files": "selected", "pipeline": "pipeline"}[kind]
    settings.write_bytes(b"original")
    first = create()
    monkeypatch.setattr(backup.shutil, "copy2", lambda *a, **kw: (_ for _ in ()).throw(OSError("disk full")))
    with pytest.raises(OSError, match="disk full"):
        create()
    # The unfinished folder has no manifest: it would never be listed, restored or pruned.
    assert sorted(p.name for p in (root / scope).iterdir()) == [first["backup_id"]]


def _fail_on(monkeypatch, live, name):
    """Make copying ``name`` into the live folder fail once (disk full part way through a restore)."""
    real = backup._copy_file
    state = {"failed": False}

    def copy(src, dst):
        if not state["failed"] and Path(dst).parent == live and Path(dst).name == name:
            state["failed"] = True
            raise OSError("disk full")
        return real(src, dst)
    monkeypatch.setattr(backup, "_copy_file", copy)



def _fail_on_second_live_copy(monkeypatch, live):
    """Fail the second file copied into the live folder, whatever its name (os.walk order varies),
    and record the live files as they were at that moment."""
    real = backup._copy_file
    state = {"copies": 0, "at_failure": None}

    def copy(src, dst):
        if Path(dst).parent == live:
            state["copies"] += 1
            if state["copies"] == 2:
                state["at_failure"] = {p.name: p.read_bytes() for p in live.iterdir() if not p.name.startswith(".")}
                raise OSError("disk full")
        return real(src, dst)
    monkeypatch.setattr(backup, "_copy_file", copy)
    return state

def test_restore_failing_part_way_puts_the_live_folder_back(storage, monkeypatch):
    root, settings, info = storage
    live = settings.parent
    (live / "a.xml").write_bytes(b"old a")
    (live / "b.xml").write_bytes(b"old b")
    snap = backup.create_backup(info)
    (live / "a.xml").write_bytes(b"new a")
    (live / "b.xml").write_bytes(b"new b")
    (live / "c.xml").write_bytes(b"new c")
    seen = _fail_on_second_live_copy(monkeypatch, live)
    with pytest.raises(OSError, match="disk full"):
        backup.restore_backup(info, snap["backup_id"])
    # The first file really was replaced before the failure, so the rollback had work to do.
    assert seen["at_failure"] != {"a.xml": b"new a", "b.xml": b"new b", "c.xml": b"new c"}
    assert {p.name: p.read_bytes() for p in live.iterdir()} == {
        "a.xml": b"new a", "b.xml": b"new b", "c.xml": b"new c"}


def test_stack_restore_rolls_back_when_a_later_undo_snapshot_fails(tmp_path, storage, monkeypatch):
    root, settings, info = storage
    other_live = tmp_path / "other"
    other_live.mkdir()
    other = {"addon_id": "plugin.video.fenlight", "addon_data_path": str(other_live)}
    settings.write_bytes(b"pov old")
    (other_live / "settings.xml").write_bytes(b"fen old")
    snap = backup.create_stack_backup([info, other])
    settings.write_bytes(b"pov new")
    (other_live / "settings.xml").write_bytes(b"fen new")
    index = SimpleNamespace(get={info["addon_id"]: info, other["addon_id"]: other}.get)
    real = backup.create_backup

    def undo_snapshot(addon, *args, **kwargs):
        if addon["addon_id"] == info["addon_id"]:  # POV restores second; its undo cannot be taken
            raise OSError("disk full")
        return real(addon, *args, **kwargs)
    monkeypatch.setattr(backup, "create_backup", undo_snapshot)
    with pytest.raises(OSError, match="disk full"):
        backup.restore_stack_backup(index, snap["backup_id"])
    assert (other_live / "settings.xml").read_bytes() == b"fen new"
    assert settings.read_bytes() == b"pov new"


def test_stack_restore_failing_part_way_rolls_back_earlier_components(tmp_path, storage, monkeypatch):
    root, settings, info = storage
    other_live = tmp_path / "other"
    other_live.mkdir()
    other = {"addon_id": "plugin.video.fenlight", "addon_data_path": str(other_live)}
    settings.write_bytes(b"pov old")
    (other_live / "settings.xml").write_bytes(b"fen old")
    snap = backup.create_stack_backup([info, other])
    settings.write_bytes(b"pov new")
    (other_live / "settings.xml").write_bytes(b"fen new")
    index = SimpleNamespace(get={info["addon_id"]: info, other["addon_id"]: other}.get)
    # Components restore in name order: Fen Light first, then POV fails.
    _fail_on(monkeypatch, settings.parent, "settings.xml")
    with pytest.raises(OSError, match="disk full"):
        backup.restore_stack_backup(index, snap["backup_id"])
    assert (other_live / "settings.xml").read_bytes() == b"fen new"
    assert settings.read_bytes() == b"pov new"


def test_stack_backup_stops_on_request_and_discards_the_partial_snapshot(storage):
    root, settings, info = storage
    settings.write_bytes(b"original")
    with pytest.raises(backup.BackupAborted):
        backup.create_stack_backup([info], should_stop=lambda: True)
    assert not list((root / "_stack").iterdir())
    assert backup.create_stack_backup([info], should_stop=lambda: False)["file_counts"] == {info["addon_id"]: 1}


@pytest.mark.parametrize("stack", [False, True])
def test_restoring_kodi_managers_own_folder_keeps_its_live_access_settings(storage, tmp_path, stack):
    root, _settings, _info = storage
    live = tmp_path / "self"
    live.mkdir()
    me = {"addon_id": backup.SELF_ID, "addon_data_path": str(live)}
    (live / "settings.xml").write_bytes(b'<setting id="auth_token">leaked</setting><setting id="allow_lan">true</setting>')
    (live / "baseline.json").write_bytes(b"old")
    snap = backup.create_stack_backup([me]) if stack else backup.create_backup(me)
    (live / "settings.xml").write_bytes(b'<setting id="auth_token">replaced</setting><setting id="allow_lan">false</setting>')
    (live / "baseline.json").write_bytes(b"new")
    if stack:
        backup.restore_stack_backup(SimpleNamespace(get={backup.SELF_ID: me}.get), snap["backup_id"])
    else:
        backup.restore_backup(me, snap["backup_id"])
    assert (live / "baseline.json").read_bytes() == b"old"
    assert b"replaced" in (live / "settings.xml").read_bytes()


def test_stack_missing_component_cannot_partially_restore_others(storage, tmp_path):
    root, settings, info = storage
    other_live = tmp_path / "other"
    other_live.mkdir()
    other = {"addon_id": "plugin.video.fenlight", "addon_data_path": str(other_live)}
    other_settings = other_live / "settings.xml"
    settings.write_text("original POV")
    other_settings.write_text("original Fen")
    snapshot = backup.create_stack_backup([info, other])
    settings.write_text("current POV")
    other_settings.write_text("current Fen")
    shutil.rmtree(root / "_stack" / snapshot["backup_id"] / info["addon_id"])
    index = SimpleNamespace(get={info["addon_id"]: info, other["addon_id"]: other}.get)
    with pytest.raises(ValueError, match="incomplete"):
        backup.restore_stack_backup(index, snapshot["backup_id"])
    assert settings.read_text() == "current POV"
    assert other_settings.read_text() == "current Fen"
    assert backup.list_backups(other["addon_id"]) == []


@pytest.mark.parametrize("damage", ["rename", "same_size", "empty_count"])
def test_restore_rejects_changed_snapshot_before_undo(storage, damage):
    root, settings, info = storage
    settings.write_bytes(b"original")
    snap = backup.create_backup(info)
    folder = root / info["addon_id"] / snap["backup_id"]
    saved = folder / "addon_data/settings.xml"
    if damage == "rename":
        saved.rename(saved.with_name("other.xml"))
    elif damage == "same_size":
        saved.write_bytes(b"modified")
    else:
        saved.unlink()
        snap["files_copied"] = False
        (folder / "manifest.json").write_text(json.dumps(snap))
    settings.write_bytes(b"live")
    with pytest.raises(ValueError, match="metadata|integrity|incomplete"):
        backup.restore_backup(info, snap["backup_id"])
    assert settings.read_bytes() == b"live"
    assert len(backup.list_backups(info["addon_id"])) == 1


def test_stack_checks_even_a_skipped_components_integrity_before_undo(storage, tmp_path):
    root, settings, info = storage
    settings.write_text("original")
    other = tmp_path / "other"
    other.mkdir()
    (other / "data.bin").write_bytes(b"a" * (1024 * 1024 + 1))
    extra = {"addon_id": "plugin.video.second", "addon_data_path": str(other)}
    snap = backup.create_stack_backup([info, extra])
    path = root / "_stack" / snap["backup_id"] / extra["addon_id"] / "data.bin"
    with path.open("r+b") as data:
        data.seek(-1, os.SEEK_END)
        data.write(b"b")
    settings.write_text("live")
    for installed in ([info, extra], [info]):
        index = SimpleNamespace(get={row["addon_id"]: row for row in installed}.get)
        with pytest.raises(ValueError, match="integrity"):
            backup.restore_stack_backup(index, snap["backup_id"])
        assert settings.read_text() == "live"
        assert backup.list_backups(info["addon_id"]) == []


@pytest.mark.parametrize("stack", [False, True])
def test_count_only_snapshot_remains_restorable(storage, stack):
    root, settings, info = storage
    settings.write_text("original")
    snap = backup.create_stack_backup([info]) if stack else backup.create_backup(info)
    folder = root / ("_stack" if stack else info["addon_id"]) / snap["backup_id"]
    snap.pop("tree_sha256", None)
    (folder / "manifest.json").write_text(json.dumps(snap))
    settings.write_text("live")
    if stack:
        backup.restore_stack_backup(SimpleNamespace(get={info["addon_id"]: info}.get), snap["backup_id"])
    else:
        backup.restore_backup(info, snap["backup_id"])
    assert settings.read_text() == "original"


@pytest.mark.parametrize("stack", [False, True])
@pytest.mark.parametrize("metadata", ["{", "[]"])
def test_corrupt_restore_manifest_is_not_treated_as_legacy(storage, stack, metadata):
    root, settings, info = storage
    settings.write_text("original")
    snapshot = backup.create_stack_backup([info]) if stack else backup.create_backup(info)
    scope = "_stack" if stack else info["addon_id"]
    (root / scope / snapshot["backup_id"] / "manifest.json").write_text(metadata)
    settings.write_text("current")
    with pytest.raises(ValueError, match="metadata"):
        if stack:
            backup.restore_stack_backup(SimpleNamespace(get={info["addon_id"]: info}.get), snapshot["backup_id"])
        else:
            backup.restore_backup(info, snapshot["backup_id"])
    assert settings.read_text() == "current"


def test_stack_does_not_restore_folders_absent_from_manifest(storage, tmp_path):
    root, settings, info = storage
    settings.write_text("original")
    snapshot = backup.create_stack_backup([info])
    extra_live = tmp_path / "extra"
    extra_live.mkdir()
    extra = {"addon_id": "plugin.video.extra", "addon_data_path": str(extra_live)}
    (extra_live / "settings.xml").write_text("current extra")
    unexpected = root / "_stack" / snapshot["backup_id"] / extra["addon_id"]
    unexpected.mkdir()
    (unexpected / "settings.xml").write_text("unexpected old extra")
    settings.write_text("current")
    index = SimpleNamespace(get={info["addon_id"]: info, extra["addon_id"]: extra}.get)
    result = backup.restore_stack_backup(index, snapshot["backup_id"])
    assert result["restored"] == [info["addon_id"]]
    assert (extra_live / "settings.xml").read_text() == "current extra"


def _self_folder(tmp_path):
    live = tmp_path / "self"
    for rel, data in {"settings.xml": "live settings", "baseline.json": "old baseline",
                      "widget_cache/rows.json": "old rows", "widget_cache/entries/a.json": "old cache",
                      "fix_backups/fix1/settings.xml": "old fix", "operations/history.sqlite3": "old history",
                      "log-history.db": "old log", "metrics_history.json": "old metrics",
                      "installer_seed.json": "old seed", "installer_result.json": "old token"}.items():
        (live / rel).parent.mkdir(parents=True, exist_ok=True)
        (live / rel).write_text(data)
    return live, {"addon_id": backup.SELF_ID, "addon_data_path": str(live)}


@pytest.mark.parametrize("kind", ["addon", "stack"])
def test_restoring_own_snapshot_keeps_internal_stores(storage, tmp_path, kind):
    live, me = _self_folder(tmp_path)
    snap = backup.create_backup(me) if kind == "addon" else backup.create_stack_backup([me])
    folder = Path(storage[0], backup.SELF_ID if kind == "addon" else "_stack", snap["backup_id"],
                  "addon_data" if kind == "addon" else backup.SELF_ID)
    # Only user configuration is in Kodi Manager's own snapshot.
    assert sorted(p.relative_to(folder).as_posix() for p in folder.rglob("*") if p.is_file()) == [
        "baseline.json", "settings.xml", "widget_cache/rows.json"]
    newer = {"fix_backups/fix2/settings.xml": "new fix", "operations/history.sqlite3": "new history",
             "log-history.db": "new log", "log-history.db-journal": "new journal",
             "widget_cache/entries/b.json": "new cache", "metrics_history.json": "new metrics",
             "installer_seed.applied": "digest", "installer_result.json": "new token",
             "baseline.json": "new baseline", "widget_cache/rows.json": "new rows", "extra.json": "new"}
    for rel, data in newer.items():
        (live / rel).parent.mkdir(parents=True, exist_ok=True)
        (live / rel).write_text(data)
    if kind == "addon":
        backup.restore_backup(me, snap["backup_id"])
    else:
        backup.restore_stack_backup(SimpleNamespace(get={backup.SELF_ID: me}.get), snap["backup_id"])
    for rel in ("fix_backups/fix1/settings.xml", "fix_backups/fix2/settings.xml", "operations/history.sqlite3",
                "log-history.db", "log-history.db-journal", "widget_cache/entries/a.json",
                "widget_cache/entries/b.json", "metrics_history.json", "installer_seed.applied",
                "installer_result.json"):
        assert (live / rel).exists(), rel
    assert (live / "operations/history.sqlite3").read_text() == "new history"
    assert (live / "installer_result.json").read_text() == "new token"
    # User configuration comes back from the snapshot; files it lacks are removed.
    assert (live / "baseline.json").read_text() == "old baseline"
    assert (live / "widget_cache/rows.json").read_text() == "old rows"
    assert not (live / "extra.json").exists()


def test_restoring_an_older_own_snapshot_that_holds_internal_stores_still_works(storage, tmp_path):
    live, me = _self_folder(tmp_path)
    snap = backup.create_backup(me)
    folder = Path(storage[0], backup.SELF_ID, snap["backup_id"], "addon_data")
    # Snapshots taken before internal stores were left out still hold them.
    (folder / "operations").mkdir()
    (folder / "operations/history.sqlite3").write_text("ancient history")
    manifest = json.loads((Path(folder).parent / "manifest.json").read_text())
    manifest.pop("tree_sha256", None)  # Legacy manifests only recorded the number of files.
    manifest["files_copied"] += 1
    (Path(folder).parent / "manifest.json").write_text(json.dumps(manifest))
    (live / "operations/history.sqlite3").write_text("new history")
    backup.restore_backup(me, snap["backup_id"])
    assert (live / "operations/history.sqlite3").read_text() == "new history"
    assert (live / "baseline.json").read_text() == "old baseline"


def test_backup_skips_transient_and_vanished_files(storage, monkeypatch):
    root, settings, info = storage
    live = settings.parent
    settings.write_text("settings")
    for name in ("cache.db-journal", "cache.db-shm", ".settings.xml.ab1_x9zq.tmp",
                 ".settings.xml.ab1_x9zq.km-tmp", "job.%s.tmp" % ("0" * 32), "gone.json"):
        (live / name).write_text("x")
    real_copy = backup._copy_file

    def racing_copy(src, dst, *args, **kwargs):
        if src.endswith("gone.json"):
            os.remove(src)  # Deleted by its add-on after the folder was listed.
        return real_copy(src, dst, *args, **kwargs)

    monkeypatch.setattr(backup, "_copy_file", racing_copy)
    snap = backup.create_backup(info)
    folder = root / info["addon_id"] / snap["backup_id"] / "addon_data"
    # A hot rollback journal is needed to recover a half-written cache.db: kept.
    assert sorted(p.name for p in folder.iterdir()) == ["cache.db-journal", "settings.xml"]
    assert snap["files_copied"] == 2
    (live / "cache.db-wal").write_text("committed pages")  # may hold data not yet in cache.db: kept
    snap = backup.create_backup(info)
    folder = root / info["addon_id"] / snap["backup_id"] / "addon_data"
    assert sorted(p.name for p in folder.iterdir()) == ["cache.db-journal", "cache.db-wal", "settings.xml"]
    assert snap["files_copied"] == 3
    stack = backup.create_stack_backup([info])
    assert stack["file_counts"] == {info["addon_id"]: 3}
    settings.write_text("changed")
    backup.restore_backup(info, snap["backup_id"])
    assert settings.read_text() == "settings"


def _torn_sqlite_db(live):
    import sqlite3
    db = str(live / "cache.db")
    conn = sqlite3.connect(db)
    conn.execute("pragma journal_mode=delete")
    conn.execute("create table t(id integer primary key, v text)")
    conn.executemany("insert into t(v) values (?)", [("a" * 500,) for _ in range(2000)])
    conn.commit()
    conn.close()
    # A writer mid-transaction whose cache spilled: cache.db already holds
    # uncommitted pages and cache.db-journal is hot.
    writer = sqlite3.connect(db, isolation_level=None)
    writer.execute("pragma cache_size=1")
    # Some SQLite builds keep a separate 20,000-page spill threshold.
    # Force the dirty pages onto disk so this is really a hot journal.
    writer.execute("pragma cache_spill=1")
    writer.execute("begin")
    writer.execute("update t set v=?", ("b" * 500,))
    writer.execute("delete from t where id>1000")
    return writer


def test_snapshot_of_a_database_locked_mid_write_is_retried_later(storage, monkeypatch):
    root, settings, info = storage
    monkeypatch.setattr(backup, "SQLITE_BUSY_SECONDS", 0.5)
    writer = _torn_sqlite_db(settings.parent)
    try:
        assert (settings.parent / "cache.db-journal").exists()
        with pytest.raises(backup.BackupAborted) as caught:
            backup.create_backup(info)
    finally:
        writer.execute("rollback")
        writer.close()
    assert caught.value.reason == "busy_database" and caught.value.deferred
    assert list((root / info["addon_id"]).iterdir()) == []  # the partial snapshot is discarded


def test_snapshot_of_a_crashed_database_keeps_its_hot_journal(storage, tmp_path):
    """A hot journal left by a crashed writer cannot be rolled back read-only: the files are kept as they are."""
    import sqlite3
    root, settings, info = storage
    live = settings.parent
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    writer = _torn_sqlite_db(elsewhere)
    try:
        for name in ("cache.db", "cache.db-journal"):
            (live / name).write_bytes((elsewhere / name).read_bytes())
    finally:
        writer.execute("rollback")
        writer.close()
    snap = backup.create_backup(info)
    folder = root / info["addon_id"] / snap["backup_id"] / "addon_data"
    assert sorted(p.name for p in folder.iterdir()) == ["cache.db", "cache.db-journal"]
    assert snap["files_copied"] == 2
    conn = sqlite3.connect(str(folder / "cache.db"))
    try:
        assert conn.execute("pragma integrity_check").fetchall() == [("ok",)]
        assert conn.execute("select count(*), sum(v like 'b%') from t").fetchone() == (2000, 0)
    finally:
        conn.close()


@pytest.mark.parametrize("side", ["cache.db-wal", "cache.db-journal"])
def test_snapshot_is_aborted_when_a_sqlite_side_file_vanishes(storage, monkeypatch, side):
    root, settings, info = storage
    live = settings.parent
    settings.write_text("settings")
    (live / "cache.db").write_text("db")
    (live / side).write_text("pages")
    real_copy = backup._copy_file

    def racing_copy(src, dst, *args, **kwargs):
        if src.endswith(side):
            os.remove(src)  # SQLite checkpointed or rolled back after cache.db was copied.
        return real_copy(src, dst, *args, **kwargs)

    monkeypatch.setattr(backup, "_copy_file", racing_copy)
    with pytest.raises(backup.BackupAborted) as caught:
        backup.create_backup(info)
    assert caught.value.deferred
    assert list((root / info["addon_id"]).iterdir()) == []  # the partial snapshot is discarded


def test_restore_still_fails_when_a_snapshot_file_vanishes(storage, monkeypatch):
    root, settings, info = storage
    settings.write_text("settings")
    snap = backup.create_backup(info)
    real_copy = backup._copy_file

    snapshot_file = str(root / info["addon_id"] / snap["backup_id"] / "addon_data" / "settings.xml")

    def racing_copy(src, dst, *args, **kwargs):
        if src == snapshot_file:
            os.remove(src)
        return real_copy(src, dst, *args, **kwargs)

    monkeypatch.setattr(backup, "_copy_file", racing_copy)
    settings.write_text("live")
    with pytest.raises(FileNotFoundError):
        backup.restore_backup(info, snap["backup_id"])
    assert settings.read_text() == "live"


# --- Low storage, unfinished snapshots, side-file order, own backups folder -----------------

MB = 1024 * 1024


def _fake_free(monkeypatch, free):
    """A fake os.statvfs reporting ``free[0]`` bytes available (a list, so tests can change it)."""
    def statvfs(path):
        return SimpleNamespace(f_bavail=free[0] // 4096, f_frsize=4096, f_bsize=4096)
    monkeypatch.setattr(backup.os, "statvfs", statvfs, raising=False)


@pytest.mark.parametrize("kind", ["backup", "files", "stack", "pipeline"])
def test_low_storage_refuses_a_snapshot_before_writing_anything(storage, monkeypatch, kind):
    root, settings, info = storage
    settings.write_bytes(b"x" * 1000)
    _fake_free(monkeypatch, [backup.LOW_STORAGE_FLOOR - 1])
    index = SimpleNamespace(get=lambda aid: info if aid == "plugin.video.pov" else None)
    take = {"backup": lambda: backup.create_backup(info),
            "files": lambda: backup.create_file_backup("selected", {"settings.xml": str(settings)}),
            "stack": lambda: backup.create_stack_backup([info]),
            "pipeline": lambda: pipeline_backup(index)}[kind]
    with pytest.raises(backup.BackupAborted) as caught:
        take()
    assert caught.value.reason == "low_storage" and not caught.value.deferred
    assert "Not enough free storage for a backup" in str(caught.value) and "MB needed" in str(caught.value)
    assert [p for p in root.rglob("*") if p.is_file()] == []  # nothing allocated or written


def test_low_storage_needs_twice_the_last_comparable_snapshot(storage, monkeypatch):
    root, settings, info = storage
    settings.write_bytes(b"x" * 1000)
    first = backup.create_backup(info)  # real statvfs: plenty of room in the test's filesystem
    assert first["total_bytes"] == 1000
    stack = backup.create_stack_backup([info])
    assert stack["total_bytes"] == 1000
    monkeypatch.setattr(backup, "LOW_STORAGE_FLOOR", 100)
    free = [1999]
    _fake_free(monkeypatch, free)
    for take in (lambda: backup.create_backup(info), lambda: backup.create_stack_backup([info])):
        with pytest.raises(backup.BackupAborted) as caught:
            take()
        assert caught.value.reason == "low_storage"
    free[0] = 2000 + 4096  # rounded down to whole blocks by the fake
    assert backup.create_backup(info)["files_copied"] == 1
    assert backup.create_stack_backup([info])["file_counts"] == {info["addon_id"]: 1}


def test_low_storage_without_a_recorded_size_estimates_from_the_source(storage, monkeypatch):
    root, settings, info = storage
    settings.write_bytes(b"x" * 5000)
    monkeypatch.setattr(backup, "LOW_STORAGE_FLOOR", 100)
    _fake_free(monkeypatch, [8192])  # less than 2 x 5000
    with pytest.raises(backup.BackupAborted):
        backup.create_backup(info)
    assert backup.storage_needed(info["addon_id"], lambda: 5000) == 10000


def test_free_space_check_is_skipped_where_statvfs_is_unavailable(storage, monkeypatch):
    root, settings, info = storage
    settings.write_bytes(b"x")
    monkeypatch.delattr(backup.os, "statvfs", raising=False)
    assert backup.free_bytes(str(root)) is None
    assert backup.create_backup(info)["files_copied"] == 1

    def broken(path):
        raise OSError("not a real filesystem")
    monkeypatch.setattr(backup.os, "statvfs", broken, raising=False)
    assert backup.create_backup(info)["files_copied"] == 1


def _orphan(folder, age):
    folder.mkdir(parents=True)
    (folder / "addon_data").mkdir()
    (folder / "addon_data" / "big.db").write_bytes(b"x" * 100)
    old = time.time() - age
    os.utime(str(folder), (old, old))
    return folder


def test_unfinished_snapshot_folders_are_pruned_once_a_day_old(storage):
    root, settings, info = storage
    settings.write_bytes(b"x")
    scope = root / info["addon_id"]
    old = _orphan(scope / "20250101-120000-0123abcd", 2 * 86400)
    recent = _orphan(scope / "20250102-120000-4567abcd", 3600)  # may be a copy still running
    other = _orphan(scope / "not-a-snapshot", 2 * 86400)
    unreadable = _orphan(scope / "20250103-120000-89abcdef", 2 * 86400)
    (unreadable / "manifest.json").write_text("{damaged")  # may be a real snapshot: kept
    snap = backup.create_backup(info)
    assert sorted(p.name for p in scope.iterdir()) == sorted([recent.name, other.name, unreadable.name, snap["backup_id"]])
    assert not old.exists()
    assert [m["backup_id"] for m in backup.list_backups(info["addon_id"])] == [snap["backup_id"]]


def test_unfinished_stack_snapshots_are_removed_when_storage_is_low(storage, monkeypatch):
    root, settings, info = storage
    settings.write_bytes(b"x")
    orphan = _orphan(root / "_stack" / "20250101-120000-0123abcd", 2 * 86400)
    monkeypatch.setattr(backup, "LOW_STORAGE_FLOOR", 1000)
    free = [500]
    _fake_free(monkeypatch, free)
    real_prune = backup.prune_orphans

    def prune_frees_space(scope, keep=()):
        removed = real_prune(scope, keep)
        free[0] += 8192 * len(removed)
        return removed
    monkeypatch.setattr(backup, "prune_orphans", prune_frees_space)
    snap = backup.create_stack_backup([info])
    assert not orphan.exists() and snap["file_counts"] == {info["addon_id"]: 1}


def test_a_side_file_listed_before_its_database_is_not_copied_raw(storage, monkeypatch):
    import sqlite3
    root, settings, info = storage
    live = settings.parent
    db = sqlite3.connect(str(live / "cache.db"))
    db.execute("pragma journal_mode=wal")
    db.execute("pragma wal_autocheckpoint=0")
    db.execute("create table t(v)")
    db.executemany("insert into t values (?)", [(i,) for i in range(100)])
    db.commit()
    try:
        assert (live / "cache.db-wal").stat().st_size > 0  # committed rows only in the -wal
        listed = backup._source_files
        monkeypatch.setattr(backup, "_source_files", lambda *a, **k: sorted(listed(*a, **k), reverse=True))
        assert backup._source_files(str(live))[0] == "cache.db-wal"
        snap = backup.create_backup(info)
    finally:
        db.close()
    folder = root / info["addon_id"] / snap["backup_id"] / "addon_data"
    assert sorted(p.name for p in folder.iterdir()) == ["cache.db"]
    copy = sqlite3.connect(str(folder / "cache.db"))
    assert copy.execute("select count(*) from t").fetchone()[0] == 100
    copy.close()


@pytest.mark.parametrize("stack", [False, True])
def test_kodi_managers_own_backups_folder_is_never_snapshotted_or_restored(storage, tmp_path, stack):
    root, settings, info = storage
    live = tmp_path / "self"
    (live / "backups" / "_stack" / "old").mkdir(parents=True)
    (live / "backups" / "_stack" / "old" / "manifest.json").write_text("{}")
    (live / "baseline.json").write_text("before")
    me = {"addon_id": backup.SELF_ID, "addon_data_path": str(live)}
    snap = backup.create_stack_backup([me]) if stack else backup.create_backup(me)
    if stack:
        folder = root / "_stack" / snap["backup_id"] / backup.SELF_ID
        assert snap["file_counts"] == {backup.SELF_ID: 1}
    else:
        folder = root / backup.SELF_ID / snap["backup_id"] / "addon_data"
        assert snap["files_copied"] == 1
    assert sorted(p.name for p in folder.iterdir()) == ["baseline.json"]
    (live / "baseline.json").write_text("after")
    (live / "backups" / "new.json").write_text("taken since")
    index = SimpleNamespace(get=lambda aid: me if aid == backup.SELF_ID else None)
    if stack:
        backup.restore_stack_backup(index, snap["backup_id"])
    else:
        backup.restore_backup(me, snap["backup_id"])
    assert (live / "baseline.json").read_text() == "before"
    assert (live / "backups" / "new.json").read_text() == "taken since"
    assert (live / "backups" / "_stack" / "old" / "manifest.json").exists()


def test_prune_folder_ignores_and_later_removes_unfinished_backups(tmp_path):
    folder = tmp_path / "kodi-manager-backups"
    for i, age in enumerate((40, 30, 20)):
        complete = folder / ("skin-layout-c%d" % i)
        complete.mkdir(parents=True)
        (complete / "manifest.json").write_text("{}")
        os.utime(str(complete), (time.time() - age, time.time() - age))
    old = _orphan(folder / "skin-layout-old", 2 * 86400)
    recent = _orphan(folder / "skin-layout-new", 60)
    removed = backup.prune_folder(str(folder), "skin-layout-", limit=2, manifest="manifest.json")
    assert sorted(removed) == ["skin-layout-c0", "skin-layout-old"]
    assert sorted(p.name for p in folder.iterdir()) == ["skin-layout-c1", "skin-layout-c2", recent.name]
    assert not old.exists()
