import pytest


def test_versions_survive_reopen_and_reject_stale_results(tmp_path):
    from agent_factory.material_store import MaterialStore, StaleMaterialVersion

    store = MaterialStore(tmp_path)
    project = store.create_draft()
    first = store.add(project, "requirements.md", b"# Goal\nGenerate a report\n")
    old_version = store.version(project)
    second = store.add(project, "notes.txt", b"weekly")
    assert store.version(project) == old_version + 1
    reopened = MaterialStore(tmp_path)
    assert {item.filename for item in reopened.list(project)} == {"requirements.md", "notes.txt"}
    with pytest.raises(StaleMaterialVersion):
        reopened.save_parse(project, first.id, old_version, {"status": "ready", "segments": []})
    reopened.remove(project, second.id)
    assert reopened.version(project) == old_version + 2
    assert [item.id for item in reopened.list(project)] == [first.id]


def test_store_rejects_unsupported_and_oversized_files(tmp_path):
    from agent_factory.material_store import MaterialStore

    store = MaterialStore(tmp_path, max_file_bytes=5)
    project = store.create_draft()
    with pytest.raises(ValueError):
        store.add(project, "program.exe", b"x")
    with pytest.raises(ValueError):
        store.add(project, "notes.txt", b"123456")
    assert store.list(project) == []
