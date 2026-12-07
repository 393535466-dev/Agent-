import asyncio
import io
import json
import time
import threading
import zipfile

from fastapi.testclient import TestClient

from test_graph import ClarifyingProvider


def test_create_reply_and_reload_project_keep_completeness(tmp_path):
    from agent_factory.api import create_app

    with TestClient(create_app(tmp_path, ClarifyingProvider())) as client:
        created = client.post("/api/projects", json={"request": "我想生成工作流"})
        assert created.status_code == 200
        waiting = created.json()
        assert waiting["phase"] == "waiting"
        assert waiting["progress"]["done"] == 1
        project_id = waiting["project_id"]

        response = client.post(f"/api/projects/{project_id}/messages", json={"message": "产品经理会使用"})
        assert response.status_code == 200
        assert response.json()["phase"] == "designed"
        assert response.json()["progress"]["done"] == 2

    with TestClient(create_app(tmp_path, ClarifyingProvider())) as client:
        restored = client.get(f"/api/projects/{project_id}")
        assert restored.status_code == 200
        assert restored.json()["spec"]["name"] == "工作流生成器"


def test_unknown_project_returns_404(tmp_path):
    from agent_factory.api import create_app

    with TestClient(create_app(tmp_path, ClarifyingProvider())) as client:
        assert client.get("/api/projects/no-such-project").status_code == 404


def test_missing_key_is_visible_without_leaking_secret(tmp_path):
    from agent_factory.api import create_app
    from agent_factory.model_provider import DeepSeekProvider

    with TestClient(create_app(tmp_path, DeepSeekProvider(""))) as client:
        response = client.post("/api/projects", json={"request": "做个工作流"})
        assert response.status_code == 200
        assert response.json()["phase"] == "error"
        assert "未配置" in response.json()["error"]


def test_external_web_origin_cannot_post_to_local_api(tmp_path):
    from agent_factory.api import create_app

    with TestClient(create_app(tmp_path, ClarifyingProvider())) as client:
        response = client.post("/api/projects", json={"request": "测试"}, headers={"Origin": "https://untrusted.example"})
        assert response.status_code == 403


def test_generated_project_is_downloadable_with_truthful_blocked_report(tmp_path):
    from agent_factory.api import create_app
    from test_generation import branch_spec

    class WorkflowProvider(ClarifyingProvider):
        async def design(self, assessment):
            return branch_spec()

    with TestClient(create_app(tmp_path, WorkflowProvider())) as client:
        project_id = client.post("/api/projects", json={"request": "我想生成工作流"}).json()["project_id"]
        client.post(f"/api/projects/{project_id}/messages", json={"message": "产品经理会使用"})
        started = client.post(f"/api/projects/{project_id}/generate")
        assert started.status_code == 202
        for _ in range(40):
            view = client.get(f"/api/projects/{project_id}").json()
            if view["phase"] != "generating":
                break
            time.sleep(0.025)
        assert view["phase"] == "blocked"
        assert view["artifact_available"] is True
        assert view["validation"]["overall"] == "blocked"
        result = client.get(f"/api/projects/{project_id}/artifact")
        assert result.status_code == 200
        with zipfile.ZipFile(io.BytesIO(result.content)) as archive:
            saved = json.loads(archive.read("validation/report.json"))
            assert saved["overall"] == "blocked"
            assert ".env" not in archive.namelist()

    async def persisted_graph_state():
        from agent_factory.graph import FactoryRuntime
        runtime = await FactoryRuntime.open(tmp_path / "sessions.sqlite", WorkflowProvider())
        try:
            return await runtime.get(project_id)
        finally:
            await runtime.close()

    state = asyncio.run(persisted_graph_state())
    assert state.phase == "blocked"
    assert state.validation["overall"] == "blocked"


def test_generation_reports_current_validation_stage(tmp_path):
    from agent_factory.api import create_app
    from test_generation import branch_spec
    from test_repair import report

    started = threading.Event()
    release = threading.Event()
    class Provider(ClarifyingProvider):
        async def design(self, assessment):
            return branch_spec()
    class Runner:
        def validate(self, project, policy):
            started.set()
            release.wait(5)
            return report("blocked", "验证暂不可用")
    with TestClient(create_app(tmp_path, Provider(), Runner())) as client:
        ident = client.post("/api/projects", json={"request": "产品经理需要文本工作流"}).json()["project_id"]
        client.post(f"/api/projects/{ident}/generate")
        assert started.wait(3)
        try:
            view = client.get(f"/api/projects/{ident}").json()
            assert view["phase"] == "generating"
            assert "验证" in view["generation_stage"]
        finally:
            release.set()


def test_user_can_confirm_manual_requirements_review(tmp_path):
    from agent_factory.api import create_app
    from agent_factory.runner import SandboxEvidence, SandboxRunner
    from test_generation import branch_spec
    class Provider(ClarifyingProvider):
        async def design(self, assessment): return branch_spec()
    spec=branch_spec()
    class Runtime:
        def available(self): return True
        def run(self, archive, timeout_seconds):
            return SandboxEvidence(nodes=[n.id for n in spec.nodes], edges=[e.model_dump() for e in spec.edges], offline_passed=True)
    with TestClient(create_app(tmp_path,Provider(),SandboxRunner(Runtime()))) as client:
        ident=client.post('/api/projects',json={'request':'产品经理需要生成工作流'}).json()['project_id']
        assert client.post(f'/api/projects/{ident}/generate').status_code==202
        for _ in range(100):
            state=client.get(f'/api/projects/{ident}').json()
            if state['phase']!='generating':break
            time.sleep(.02)
        assert state['phase']=='partial' and state['validation']['requirements']['status']=='blocked'
        assert client.post(f'/api/projects/{ident}/acceptance',json={'confirm_reviewed':False}).status_code==400
        approved=client.post(f'/api/projects/{ident}/acceptance',json={'confirm_reviewed':True})
        assert approved.status_code==200 and approved.json()['phase']=='passed'
        assert approved.json()['validation']['requirements']['status']=='passed'
        with zipfile.ZipFile(io.BytesIO(client.get(f'/api/projects/{ident}/artifact').content)) as archive:
            assert json.loads(archive.read('validation/report.json'))['requirements']['status']=='passed'
