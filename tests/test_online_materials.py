import httpx
import pytest


@pytest.mark.asyncio
async def test_ocr_incomplete_page_is_not_success():
    from agent_factory.online_materials import DeepSeekMaterialClient
    def response(request):
        assert request.url.path == "/v1/tools/ocr"
        assert b'text_recognition' in request.content
        return httpx.Response(200, json={"page_count": 2, "pages": [
            {"index": 0, "text": "目标：日报", "finish_reason": "stop"},
            {"index": 1, "text": "内容截断", "finish_reason": "length"}]})
    client = DeepSeekMaterialClient("test-token", transport=httpx.MockTransport(response))
    result = await client.ocr("scan.pdf", b"synthetic")
    assert result.status == "partial" and result.missing_locations == ["第 2 页"]
    assert result.segments[0].kind == "ocr" and "第 1 页" in result.segments[0].locator


@pytest.mark.asyncio
async def test_ocr_http_200_error_is_not_success():
    from agent_factory.online_materials import DeepSeekMaterialClient, OnlineMaterialError
    transport = httpx.MockTransport(lambda _: httpx.Response(200, json={"error": {"message": "failed"}}))
    with pytest.raises(OnlineMaterialError):
        await DeepSeekMaterialClient("test-token", transport=transport).ocr("scan.pdf", b"x")


@pytest.mark.asyncio
async def test_visual_upload_uses_expiration_and_reports_delete_failure():
    from agent_factory.online_materials import DeepSeekMaterialClient
    calls = []
    def response(request):
        calls.append((request.method, request.url.path))
        if request.url.path == "/files" and request.method == "POST":
            assert b'rich_layout_recognition' in request.content and b'3600' in request.content
            return httpx.Response(200, json={"id": "file-test"})
        if request.url.path == "/chat/completions":
            return httpx.Response(200, json={"choices": [{"finish_reason": "stop", "message": {"content": "图中可能包含人工审核节点"}}]})
        return httpx.Response(500)
    result = await DeepSeekMaterialClient("test-token", transport=httpx.MockTransport(response)).interpret_visual("a.pdf", b"x")
    assert result.text and result.deletion_confirmed is False
    assert ("DELETE", "/files/file-test") in calls


def test_online_recognition_requires_explicit_consent(tmp_path):
    from fastapi.testclient import TestClient
    from agent_factory.api import create_app
    from test_material_api import MaterialProvider
    with TestClient(create_app(tmp_path, MaterialProvider())) as client:
        draft = client.post("/api/materials/drafts").json()["project_id"]
        material = client.post(f"/api/materials/{draft}/files", files={"file": ("scan.pdf", b"broken")}).json()["materials"][0]
        result = client.post(f"/api/materials/{draft}/files/{material['id']}/online", json={"mode": "ocr", "confirm_upload": False})
        assert result.status_code == 400


def test_online_ocr_updates_version_and_keeps_recognition_pending(tmp_path):
    import io, time
    from fastapi.testclient import TestClient
    from pypdf import PdfWriter
    from agent_factory.api import create_app
    from agent_factory.material_parsing import ParseResult, SourceSegment
    from test_material_api import MaterialProvider
    class Online:
        async def ocr(self, filename, content):
            return ParseResult(status="ready", segments=[SourceSegment(id="ocr1", path=filename, locator="第 1 页（OCR 识别）", text="生成日报", kind="ocr")])
    writer = PdfWriter(); writer.add_blank_page(width=100, height=100)
    data = io.BytesIO(); writer.write(data)
    with TestClient(create_app(tmp_path, MaterialProvider(), online_client=Online())) as client:
        draft = client.post("/api/materials/drafts").json()["project_id"]
        file = client.post(f"/api/materials/{draft}/files", files={"file": ("scan.pdf", data.getvalue())}).json()["materials"][0]
        before = client.post("/api/projects", json={"project_id": draft}).json()
        assert before["phase"] == "waiting"
        started = client.post(f"/api/materials/{draft}/files/{file['id']}/online", json={"mode": "ocr", "confirm_upload": True})
        assert started.status_code == 202
        for _ in range(100):
            result = client.get(f"/api/projects/{draft}").json()
            if result.get("online_processing") is False and result["materials"][0]["online_status"] == "completed":
                break
            time.sleep(0.01)
        assert result.get("online_processing") is False
        assert result["material_version"] > before["material_version"]
        assert result["phase"] == "waiting" and result["spec"] is None
        assert result["assessment"]["items"][0]["evidence"][0]["kind"] == "ocr"


@pytest.mark.asyncio
@pytest.mark.parametrize(('code', 'expected'), [(401, '凭据'), (402, '余额'), (429, '过多')])
async def test_online_errors_are_visible_without_leaking_response(code, expected):
    from agent_factory.online_materials import DeepSeekMaterialClient, OnlineMaterialError
    transport = httpx.MockTransport(lambda _: httpx.Response(code, text='service error'))
    with pytest.raises(OnlineMaterialError, match=expected):
        await DeepSeekMaterialClient('test-token', transport=transport).ocr('scan.pdf', b'x')


@pytest.mark.asyncio
async def test_visual_file_is_deleted_even_if_model_fails():
    from agent_factory.online_materials import DeepSeekMaterialClient
    calls = []
    def response(request):
        calls.append((request.method, request.url.path))
        if request.url.path == '/files': return httpx.Response(200, json={'id': 'file-test'})
        if request.url.path == '/chat/completions': return httpx.Response(402)
        return httpx.Response(200, json={'deleted': True})
    result = await DeepSeekMaterialClient('test-token', transport=httpx.MockTransport(response)).interpret_visual('x.pdf', b'x')
    assert '余额' in result.error and result.deletion_confirmed
    assert ('DELETE', '/files/file-test') in calls


def test_restart_marks_online_processing_as_interrupted(tmp_path):
    from agent_factory.material_store import MaterialStore
    store = MaterialStore(tmp_path); project = store.create_draft()
    item = store.add(project, 'scan.pdf', b'pdf')
    store.save_parse(project, item.id, store.version(project), {'status': 'needs_ocr', 'segments': []})
    store.begin_online(project, item.id, 'ocr')
    MaterialStore(tmp_path).recover_interrupted()
    recovered = store.list(project)[0]
    assert recovered.status == 'needs_ocr' and recovered.online_status == 'interrupted'


def test_online_ocr_keeps_new_text_when_local_page_already_has_text(tmp_path):
    import time
    from fastapi.testclient import TestClient
    from agent_factory.api import create_app
    from agent_factory.material_parsing import ParseResult, SourceSegment
    from test_material_api import MaterialProvider
    from test_material_parsing import tiny_pdf
    class Online:
        async def ocr(self, filename, content):
            return ParseResult(status='ready', segments=[SourceSegment(id='ocr', path=filename, locator='第 1 页（OCR 识别）', text='图片里的额外需求', kind='ocr')])
    with TestClient(create_app(tmp_path, MaterialProvider(), online_client=Online())) as client:
        draft = client.post('/api/materials/drafts').json()['project_id']
        item = client.post(f'/api/materials/{draft}/files', files={'file': ('mixed.pdf', tiny_pdf())}).json()['materials'][0]
        assert item['status'] == 'ready'
        assert client.post(f'/api/materials/{draft}/files/{item["id"]}/online', json={'mode':'ocr', 'confirm_upload':True}).status_code == 202
        for _ in range(100):
            current = client.get(f'/api/materials/{draft}').json()
            if not current['processing']: break
            time.sleep(.01)
        sources = client.get(f'/api/materials/{draft}/files/{item["id"]}/sources').json()['segments']
        assert any(part['kind'] == 'ocr' and '额外需求' in part['text'] for part in sources)
        assert any(part['kind'] == 'text' for part in sources)


@pytest.mark.asyncio
async def test_each_material_batch_uses_only_one_http_attempt():
    from agent_factory.material_parsing import SourceSegment
    from agent_factory.model_provider import DeepSeekProvider, ModelResponseError
    calls=[]
    def response(request):
        calls.append(request)
        return httpx.Response(200,json={'choices':[{'finish_reason':'stop','message':{'content':'not-json'}}]})
    provider=DeepSeekProvider('test-token',transport=httpx.MockTransport(response))
    with pytest.raises(ModelResponseError):
        await provider.extract_material_sources([SourceSegment(id='a',path='x',locator='1',text='test')])
    assert len(calls)==1
