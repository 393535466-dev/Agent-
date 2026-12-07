from fastapi.testclient import TestClient
from agent_factory.models import RequirementAssessment, RequirementItem
from test_graph import ClarifyingProvider


class MaterialProvider(ClarifyingProvider):
    async def extract_material_sources(self, sources):
        return {"claims": [{"id": "goal", "label": "目标", "value": "生成日报", "segment_id": s.id, "quote": "生成日报"}
                           for s in sources if "生成日报" in s.text]}
    async def analyze_with_sources(self, messages, claims):
        return RequirementAssessment(summary="日报", items=[RequirementItem(id="goal", label="目标", status="confirmed", source="document", value="生成日报")])


def test_upload_only_start_and_resume_with_evidence(tmp_path):
    from agent_factory.api import create_app
    with TestClient(create_app(tmp_path, MaterialProvider())) as client:
        draft = client.post("/api/materials/drafts").json()["project_id"]
        upload = client.post(f"/api/materials/{draft}/files", files={"file": ("prd.md", "目标：生成日报".encode(), "text/markdown")})
        assert upload.status_code == 200
        assert upload.json()["materials"][0]["status"] == "ready"
        created = client.post("/api/projects", json={"request": "", "project_id": draft})
        assert created.status_code == 200
        project = created.json()
        assert project["phase"] == "designed"
        assert project["assessment"]["items"][0]["evidence"][0]["quote"] == "生成日报"
        source = client.get(f"/api/materials/{draft}/files/{upload.json()['materials'][0]['id']}/sources").json()
        assert source["segments"][0]["locator"] == "第 1-1 行"
        citation = project["assessment"]["items"][0]["evidence"][0]
        assert citation["material_id"] == upload.json()["materials"][0]["id"]
        assert citation["segment_id"] == source["segments"][0]["id"]
    with TestClient(create_app(tmp_path, MaterialProvider())) as client:
        assert client.get(f"/api/projects/{draft}").json()["materials"][0]["filename"] == "prd.md"


def test_attachment_change_invalidates_design(tmp_path):
    from agent_factory.api import create_app
    with TestClient(create_app(tmp_path, MaterialProvider())) as client:
        draft = client.post("/api/materials/drafts").json()["project_id"]
        file = client.post(f"/api/materials/{draft}/files", files={"file": ("prd.md", "生成日报".encode())}).json()["materials"][0]
        assert client.post("/api/projects", json={"request": "", "project_id": draft}).json()["phase"] == "designed"
        result = client.post(f"/api/materials/{draft}/files", files={"file": ("broken.pdf", b"not a pdf")})
        assert result.status_code == 200
        changed = result.json()["project"]
        assert changed["phase"] == "waiting" and changed["spec"] is None
        assert not changed["artifact_available"]
        assert client.get(f"/api/projects/{draft}/artifact").status_code == 404
        broken = next(item for item in changed["materials"] if item["filename"] == "broken.pdf")
        restored = client.delete(f"/api/materials/{draft}/files/{broken['id']}")
        assert restored.status_code == 200 and restored.json()["project"]["phase"] == "designed"
        assert client.delete(f"/api/materials/{draft}/files/{file['id']}").status_code == 200


def test_untrusted_archive_is_rejected_without_saving(tmp_path):
    import io, zipfile
    from agent_factory.api import create_app
    data = io.BytesIO()
    with zipfile.ZipFile(data, "w") as archive:
        archive.writestr("../escape.py", "bad")
    with TestClient(create_app(tmp_path, MaterialProvider())) as client:
        draft = client.post("/api/materials/drafts").json()["project_id"]
        response = client.post(f"/api/materials/{draft}/files", files={"file": ("source.zip", data.getvalue())})
        assert response.status_code == 400
        assert client.get(f"/api/materials/{draft}").json()["materials"] == []


def test_generation_cannot_race_an_attachment_change(tmp_path, monkeypatch):
    import threading
    import time
    import agent_factory.api as api
    entered = threading.Event(); release = threading.Event()
    original = api.parse_material
    def slow_parse(filename, content):
        entered.set(); release.wait(5)
        return original(filename, content)
    monkeypatch.setattr(api, "parse_material", slow_parse)
    with TestClient(api.create_app(tmp_path, MaterialProvider())) as client:
        project = client.post("/api/projects", json={"request": "产品经理需要生成工作流"}).json()["project_id"]
        uploader = threading.Thread(target=lambda: client.post(f"/api/materials/{project}/files", files={"file": ("prd.md", "生成日报".encode())}))
        uploader.start(); assert entered.wait(3)
        response = []
        generator = threading.Thread(target=lambda: response.append(client.post(f"/api/projects/{project}/generate")))
        generator.start(); time.sleep(0.08)
        try:
            assert generator.is_alive(), "生成应等待正在进行的资料变更"
        finally:
            release.set(); uploader.join(5); generator.join(5)
        assert response[0].status_code in (202, 409)


def test_delete_task_removes_local_materials_and_checkpoints(tmp_path):
    from agent_factory.api import create_app
    with TestClient(create_app(tmp_path, MaterialProvider())) as client:
        project = client.post("/api/materials/drafts").json()["project_id"]
        client.post(f"/api/materials/{project}/files", files={"file": ("prd.md", "生成日报".encode())})
        client.post("/api/projects", json={"project_id": project})
        assert (tmp_path / "materials" / project).is_dir()
        assert client.delete(f"/api/projects/{project}").status_code == 200
        assert not (tmp_path / "materials" / project).exists()
        assert client.get(f"/api/projects/{project}").status_code == 404
        assert client.get(f"/api/materials/{project}").status_code == 404


def test_skip_unreadable_material_keeps_file_but_reassesses_requirements(tmp_path):
    from agent_factory.api import create_app
    with TestClient(create_app(tmp_path, MaterialProvider())) as client:
        draft = client.post("/api/materials/drafts").json()["project_id"]
        client.post(f"/api/materials/{draft}/files", files={"file": ("prd.md", "生成日报".encode())})
        broken = client.post(f"/api/materials/{draft}/files", files={"file": ("scan.pdf", b"bad")}).json()["materials"][-1]
        assert client.post("/api/projects", json={"project_id": draft}).json()["phase"] == "waiting"
        skipped = client.post(f"/api/materials/{draft}/files/{broken['id']}/inclusion", json={"included": False})
        assert skipped.status_code == 200 and skipped.json()["project"]["phase"] == "designed"
        assert len(skipped.json()["materials"]) == 2
        assert skipped.json()["materials"][-1]["included"] is False
        restored = client.post(f"/api/materials/{draft}/files/{broken['id']}/inclusion", json={"included": True})
        assert restored.json()["project"]["phase"] == "waiting"


def test_only_one_server_can_mutate_the_same_data_directory(tmp_path):
    import pytest
    from agent_factory.api import create_app
    with TestClient(create_app(tmp_path, MaterialProvider())):
        with pytest.raises(RuntimeError, match='已运行'):
            with TestClient(create_app(tmp_path, MaterialProvider())):
                pass
    with TestClient(create_app(tmp_path, MaterialProvider())) as client:
        assert client.get('/api/health').status_code == 200


def test_explicitly_acknowledging_missing_portions_keeps_readable_sources(tmp_path):
    import io, zipfile
    from agent_factory.api import create_app
    content = io.BytesIO()
    with zipfile.ZipFile(content, 'w') as archive:
        archive.writestr('prd.md', '生成日报')
        archive.writestr('notes.md', b'missing\x00content')
    with TestClient(create_app(tmp_path, MaterialProvider())) as client:
        draft=client.post('/api/materials/drafts').json()['project_id']
        material=client.post(f'/api/materials/{draft}/files',files={'file':('docs.zip',content.getvalue())}).json()['materials'][0]
        assert client.post('/api/projects',json={'project_id':draft}).json()['phase']=='waiting'
        result=client.post(f'/api/materials/{draft}/files/{material["id"]}/coverage',json={'acknowledge':True})
        assert result.status_code==200 and result.json()['project']['phase']=='designed'
        assert result.json()['materials'][0]['acknowledged_missing'] is True
        assert result.json()['project']['assessment']['items'][0]['evidence'][0]['quote']=='生成日报'


def test_multiple_uploads_trigger_one_material_analysis(tmp_path):
    from agent_factory.api import create_app
    class Counting(MaterialProvider):
        def __init__(self): self.extractions=0
        async def extract_material_sources(self,sources):
            self.extractions += 1
            return await super().extract_material_sources(sources)
    provider=Counting()
    with TestClient(create_app(tmp_path,provider)) as client:
        project=client.post('/api/projects',json={'request':'产品经理需要生成工作流'}).json()['project_id']
        response=client.post(f'/api/materials/{project}/files/batch',files=[('files',(f'{i}.md','生成日报'.encode())) for i in range(3)])
        assert response.status_code==200
        assert len(response.json()['materials'])==3 and provider.extractions==1
