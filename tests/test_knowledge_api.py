from __future__ import annotations

import json
import re
from contextlib import closing
from io import BytesIO
from threading import Event
from time import monotonic, sleep
from urllib.parse import quote

import pytest
from fastapi.testclient import TestClient as Browser
from fixture_http import AdminClient as TestClient
from langchain_core.messages import AIMessage

from backend.app import app
from scripts.http_session import login_client
from src.knowledge.corpus import ImportFailure
from src.runtime.service import RunService
from src.runtime.sqlite_repository import SQLiteRunRepository
from test_multiformat_knowledge import image_bytes

FILES = [("files", ("people.md", b"# People\n\nMara Vale founded Cedar Institute.", "text/markdown")),
         ("files", ("institute.txt", b"Cedar Institute is located in Northbridge.", "text/plain"))]


class PlannerLLM:
    def invoke(self, _prompt):
        return AIMessage(content=json.dumps({"sub_questions": [
            {"id": "sq_1", "question": "What institute did Mara Vale found?", "keywords": ["Mara Vale"], "depends_on": []},
            {"id": "sq_2", "question": "Where is that institute located?", "keywords": ["located"], "depends_on": ["sq_1"]},
        ], "retrieval_strategy": "sequential"}))


class ValidatorLLM:
    def invoke(self, prompt):
        sq_id = ""
        supporting = []
        for line in prompt.splitlines():
            group = re.match(r"\[(sq_\d+)\]", line)
            if group:
                sq_id = group[1]
            chunk = re.search(r"chunk_id=([a-f0-9]+)", line)
            if chunk:
                supporting.append({"sq_id": sq_id, "chunk_id": chunk[1]})
        return AIMessage(content=json.dumps({"answer": "Northbridge", "verified": True,
            "failure_type": "none", "supporting_evidence": supporting, "verification_note": "Test evidence checked"}))


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("MAQA_KNOWLEDGE_DIR", str(tmp_path / "knowledge"))
    monkeypatch.setenv("MAQA_SYSTEMS_DIR", str(tmp_path / "systems"))
    monkeypatch.setenv("MAQA_EXPERIMENT_CATALOG_PATH", str(tmp_path / "no-experiments.json"))
    monkeypatch.setattr("src.agents.planner.default_llm", lambda *_: PlannerLLM())
    monkeypatch.setattr("src.agents.answer_validator.default_llm", lambda *_: ValidatorLLM())
    original = app.state.run_service_factory
    app.state.run_service_factory = lambda: RunService(SQLiteRunRepository(tmp_path / "runs.sqlite3"))
    try:
        with TestClient(app) as result:
            yield result
    finally:
        app.state.run_service_factory = original


def test_upload_run_and_history_preserve_cross_file_provenance(client):
    imported = client.post("/api/v1/knowledge/sources", data={"name": "English notes"}, files=FILES)
    assert imported.status_code == 200
    source = imported.json()
    source_id = source["source_id"]
    assert source["current_version"] == 1 and source["file_count"] == 2
    options = client.get("/api/v1/system/options").json()
    choice = next(item for item in options["sources"] if item["source_id"] == source_id)
    assert choice["record_id"] is None and choice["example_question"] is None
    assert choice["versions"] == [1]
    assert "original_name" not in str(choice)
    preview = client.get(f"/api/v1/knowledge/sources/{source_id}/versions/1/chunks?limit=1&offset=1").json()
    assert preview["total"] == 2 and len(preview["items"]) == 1
    response = client.post("/api/v1/qa/stream", json={"question": "Which city hosts the institute founded by Mara Vale?",
                          "source_id": source_id, "source_version": 1, "workflow_id": "multi_hop_qa_fixed"})
    assert response.status_code == 200
    events = [json.loads(block.split("data: ")[1]) for block in response.text.strip().split("\n\n")]
    run_id = events[0]["run_id"]
    detail = client.get(f"/api/v1/runs/{run_id}").json()
    assert detail["run"]["final_state"]["answer"] == "Northbridge"
    evidence = detail["run"]["final_state"]["supporting_evidence"]
    assert {item["filename"] for item in evidence} == {"people.md", "institute.txt"}
    assert all(item["source_version"] == 1 and item["chunk_id"] and item["line_start"] for item in evidence)
    assert detail["run"]["context"]["record_id"] is None
    client.post(f"/api/v1/knowledge/sources/{source_id}/versions",
                files=[("files", ("updated.txt", b"Cedar Institute relocated to Southport."))])
    old = client.get(f"/api/v1/runs/{run_id}").json()
    assert old["run"]["context"]["config_snapshot"]["source"]["version"] == 1
    assert old["run"]["final_state"]["supporting_evidence"] == evidence
    old_run = client.post("/api/v1/qa/stream", json={"question": "Where?", "source_id": source_id,
                          "source_version": 1, "workflow_id": "multi_hop_qa_fixed"})
    assert old_run.status_code == 200
    # Deleting the selectable source must not invalidate frozen releases or history.
    system = client.post("/api/v1/systems", json={"name": "Pinned materials", "description": "",
        "workflow_id": "multi_hop_qa_fixed", "source_id": source_id, "source_version": 1})
    assert system.status_code == 201
    system_id = system.json()["system_id"]
    published = client.post(f"/api/v1/systems/{system_id}/versions", json={"expected_revision": 1})
    assert published.status_code == 200
    assert client.delete(f"/api/v1/knowledge/sources/{source_id}").json()["deleted"] is True
    assert client.get(f"/api/v1/runs/{run_id}").json() == old
    assert client.get(f"/api/v1/systems/{system_id}").json()["versions"][0] == published.json()
    replay = client.post("/api/v1/qa/stream", json={"question": "Where?", "system_id": system_id, "system_version": "v1"})
    assert replay.status_code == 200
    replay_events = [json.loads(block.split("data: ")[1]) for block in replay.text.strip().split("\n\n")]
    replay_detail = client.get(f"/api/v1/runs/{replay_events[0]['run_id']}").json()
    assert replay_detail["run"]["status"] == "completed"
    assert replay_detail["run"]["final_state"]["answer"] == "Northbridge"


def test_delete_removes_all_versions_and_blocks_new_use_but_keeps_other_sources(client):
    first = client.post("/api/v1/knowledge/sources", data={"name": "First"}, files=FILES).json()["source_id"]
    second = client.post("/api/v1/knowledge/sources", data={"name": "Second"}, files=FILES).json()["source_id"]
    client.post(f"/api/v1/knowledge/sources/{first}/versions", files=FILES)
    for _ in range(2):
        deleted = client.delete(f"/api/v1/knowledge/sources/{first}")
        assert deleted.status_code == 200 and deleted.json() == {"source_id": first, "deleted": True}
    assert [s["source_id"] for s in client.get("/api/v1/knowledge/sources").json()["items"]] == [second]
    assert all(s["source_id"] != first for s in client.get("/api/v1/system/options").json()["sources"])
    assert client.get(f"/api/v1/knowledge/sources/{first}").status_code == 404
    for version in (1, 2):
        assert client.get(f"/api/v1/knowledge/sources/{first}/versions/{version}/chunks").status_code == 404
    assert client.post(f"/api/v1/knowledge/sources/{first}/versions", files=FILES).status_code == 404
    assert client.post("/api/v1/qa/stream", json={"question": "Where?", "source_id": first, "source_version": 1}).status_code == 422
    assert client.delete("/api/v1/knowledge/sources/unknown").status_code == 404
    assert client.delete("/api/v1/knowledge/sources/hotpotqa_fixture").status_code == 404


def test_delete_rejects_active_imports_and_allows_failed_records(client):
    failed = client.post("/api/v1/knowledge/sources", data={"name": "Bad"}, files=[("files", ("bad.txt", b"\xff"))])
    source_id = failed.json()["detail"]["source_id"]
    with app.state.knowledge_store.connection() as db:
        db.execute("UPDATE versions SET status='importing' WHERE source_id=?", (source_id,))
    response = client.delete(f"/api/v1/knowledge/sources/{source_id}")
    assert response.status_code == 409 and response.json()["detail"]["code"] == "source_importing"
    assert client.get(f"/api/v1/knowledge/sources/{source_id}").status_code == 200
    app.state.knowledge_store.recover_interrupted()
    assert client.delete(f"/api/v1/knowledge/sources/{source_id}").status_code == 200


def test_import_accepts_fifty_files_but_rejects_the_fifty_first(client):
    files = [("files", (f"note-{i:02d}.txt", b"Fabric care instructions.")) for i in range(50)]
    created = client.post("/api/v1/knowledge/sources", data={"name": "Fabric notes"}, files=files)
    assert created.status_code == 200
    assert created.json()["file_count"] == 50
    source_id = created.json()["source_id"]
    versions = f"/api/v1/knowledge/sources/{source_id}/versions"
    updated = client.post(versions, files=files)
    assert updated.status_code == 200
    assert updated.json()["current_version"] == 2
    assert updated.json()["versions"][0]["file_count"] == 50

    rejected = client.post(versions, files=[*files, ("files", ("extra.txt", b"Extra fabric notes."))])
    assert rejected.status_code == 422
    assert rejected.json()["detail"] == {
        "source_id": source_id, "version": 3,
        "code": "file_count", "message": "每次请选择 1 至 50 个文件。",
    }
    assert client.get(f"/api/v1/knowledge/sources/{source_id}").json()["current_version"] == 2


def test_upload_still_rejects_files_over_the_combined_size_limit(client, monkeypatch):
    monkeypatch.setattr('backend.knowledge_api.MAX_TOTAL_BYTES', 1024)
    monkeypatch.setattr('src.knowledge.corpus.MAX_TOTAL_BYTES', 1024)
    content = b"x" * 200
    files = [("files", (f"note-{i}.txt", content)) for i in range(6)]
    rejected = client.post("/api/v1/knowledge/sources", data={"name": "Oversized notes"}, files=files)
    assert rejected.status_code == 422
    assert rejected.json()["detail"]["code"] == "total_too_large"


@pytest.mark.parametrize('suffix', ['doc', 'xls'])
def test_legacy_office_upload_explains_required_conversion(client, suffix):
    response = client.post('/api/v1/knowledge/sources', data={'name': '旧表'},
                           files={'files': (f'test.{suffix}', b'old binary')})
    assert response.status_code == 422
    assert '另存为 .docx/.xlsx' in response.json()['detail']['message']


def test_upload_refuses_an_oversized_file(client, monkeypatch):
    monkeypatch.setattr('backend.knowledge_api.MAX_FILE_BYTES', 16)
    monkeypatch.setattr('src.knowledge.corpus.MAX_FILE_BYTES', 16)
    response = client.post('/api/v1/knowledge/sources', data={'name': '大文件'},
                           files={'files': ('big.txt', b'x' * 17)})
    assert response.status_code == 422
    assert response.json()['detail']['code'] == 'file_too_large'


def await_result(read):
    deadline = monotonic() + 8
    while monotonic() < deadline:
        result = read()
        if result is not None:
            return result
        sleep(0.025)
    pytest.fail('后台状态未在期限内就绪')


def test_member_can_open_versioned_image_from_chat(client, monkeypatch):
    from PIL import Image

    release = Event()
    vision_entered = Event()
    filename = '吊卡 AB123.png'
    original = image_bytes()

    def vision(_self, raw, mime):
        assert raw == original and mime == 'image/png'
        vision_entered.set()
        assert release.wait(8)
        return '- **卡号** AB123\n- **面料名称** 棉麻\n- **克重** 195 g/m²'

    monkeypatch.setattr('src.knowledge.vision.VisionReader.__call__', vision)
    url = '/api/v1/knowledge/sources'
    upload = client.post(url, data={'name': '吊卡资料'}, files=[
        ('files', ('a.txt', b'Care instructions for general fabrics.')),
        ('files', (filename, original)),
    ])
    try:
        assert upload.status_code == 202
        assert vision_entered.wait(5)
        accepted = upload.json()
        version = accepted['import_version']
        source = f"{url}/{accepted['source_id']}"
        asset = f'{source}/versions/{version}/files/{quote(filename)}'
        assert client.get(asset).status_code == 404
        app.state.knowledge_store.recover_interrupted()
        assert client.get(source).json()['versions'][0]['processed_files'] == 1
        assert client.get(source).json()['versions'][0]['status'] == 'importing'
    finally:
        release.set()

    def ready_version():
        current = client.get(source).json()['versions'][0]
        return current if current['status'] != 'importing' else None

    ready = await_result(ready_version)
    assert ready['status'] == 'ready', ready
    assert ready['processed_files'] == ready['total_files'] == 2
    assert client.get(asset).content == original
    thumbnail = client.get(f'{asset}?thumbnail=true')
    with Image.open(BytesIO(thumbnail.content)) as image:
        assert image.width == 480

    class Router:
        def invoke(self, prompt):
            return AIMessage(content=json.dumps({'intent': 'standalone', 'resolved_question': 'AB123 克重',
                'knowledge_question': 'AB123 克重', 'general_question': '', 'clarification': '', 'used_message_ids': []}))

    class FabricPlanner:
        def invoke(self, prompt):
            return AIMessage(content=json.dumps({'sub_questions': [
                {'id': 'sq_1', 'question': 'AB123 克重', 'keywords': ['AB123'], 'depends_on': []}],
                'retrieval_strategy': 'sequential'}))

    class FabricValidator(ValidatorLLM):
        def invoke(self, prompt):
            result = json.loads(super().invoke(prompt).content)
            result['answer'] = '195 g/m²'
            return AIMessage(content=json.dumps(result))

    monkeypatch.setattr('src.llm.build_chat_model', lambda *_: Router())
    monkeypatch.setattr('src.agents.planner.default_llm', lambda *_: FabricPlanner())
    monkeypatch.setattr('src.agents.answer_validator.default_llm', lambda *_: FabricValidator())
    systems = client.post('/api/v1/systems', json={'name': '吊卡问答', 'description': '',
        'workflow_id': 'multi_hop_qa_fixed', 'source_id': accepted['source_id'], 'source_version': version})
    assert systems.status_code == 201, systems.text
    system_id = systems.json()['system_id']
    assert client.post(f'/api/v1/systems/{system_id}/versions', json={'expected_revision': 1}).status_code == 200

    with closing(Browser(app, base_url='http://localhost:8100', client=('127.0.0.1', 50001))) as member:
        assert member.get(asset).status_code == 401
        login_client(member, 'user', 'user123')
        preview = member.get(asset)
        assert preview.status_code == 200 and preview.headers['content-type'] == 'image/png'
        assert preview.headers['cache-control'] == 'private, no-store, no-transform'
        assert member.get(f'{source}/versions/{version}/files/a.txt').status_code == 404
        assert member.get(f'{source}/versions/{version}/files/folder%5C{quote(filename)}').status_code == 404
        assert member.post(f'{source}/versions', files=FILES).status_code == 403
        chat = member.post('/api/v1/conversations', json={'system_id': system_id, 'system_version': 'v1',
            'client_request_id': 'fabric-chat'})
        assert chat.status_code == 201, chat.text
        messages = f"/api/v1/conversations/{chat.json()['conversation_id']}/messages"
        assert member.post(messages, json={'question': 'AB123 克重', 'client_request_id': 'fabric-first'}).status_code == 202

        def finished_message():
            items = member.get(messages).json()['items']
            return items[-1] if items and items[-1]['status'] in {'completed', 'failed'} else None

        completed = await_result(finished_message)
        evidence = next(item for item in completed['result']['supporting_evidence'] if item.get('asset_filename'))
        assert evidence['source_id'] == accepted['source_id']
        assert evidence['source_version'] == version
        assert evidence['asset_filename'] == filename and evidence['extraction'] == 'vision'
        assert 'original_name' not in evidence

        monkeypatch.setattr('src.knowledge.vision.VisionReader.__call__',
                            lambda *_: (_ for _ in ()).throw(ImportFailure('vision_disabled', '视觉解析未启用。')))
        failed = client.post(f'{source}/versions', files={'files': (filename, original)})
        assert failed.status_code == 202
        assert await_result(ready_version)['error']['code'] == 'vision_disabled'
        assert client.get(source).json()['current_version'] == version
        assert member.get(asset).content == original
        assert member.get(messages).json()['items'][-1]['result']['supporting_evidence'] == completed['result']['supporting_evidence']


def test_failed_version_has_an_id_and_keeps_last_ready_version(client):
    source_id = client.post("/api/v1/knowledge/sources", data={"name": "Notes"}, files=FILES).json()["source_id"]
    failed = client.post(f"/api/v1/knowledge/sources/{source_id}/versions", files=[("files", ("bad.txt", b"\xff"))])
    assert failed.status_code == 422
    assert failed.json()["detail"] == {"source_id": source_id, "version": 2,
            "code": "invalid_encoding", "message": "bad.txt：请使用 UTF-8 编码。"}
    detail = client.get(f"/api/v1/knowledge/sources/{source_id}").json()
    assert detail["status"] == "failed" and detail["current_version"] == 1
    assert client.get(f"/api/v1/knowledge/sources/{source_id}/versions/2/chunks").status_code == 404
    assert client.post("/api/v1/qa/stream", json={"question": "Q", "source_id": source_id, "source_version": 2}).status_code == 422
    assert client.get("/api/v1/knowledge/sources").json()["items"][0]["source_id"] == source_id


def test_failed_first_import_does_not_appear_in_run_options(client):
    response = client.post("/api/v1/knowledge/sources", data={"name": "Bad"}, files=[("files", ("scan.pdf", b"text"))])
    assert response.status_code == 422
    source_id = response.json()["detail"]["source_id"]
    assert all(item["source_id"] != source_id for item in client.get("/api/v1/system/options").json()["sources"])
    assert client.get("/api/v1/knowledge/sources/unknown").status_code == 404


def test_document_citations_reject_unknown_ids_and_backfill_real_locations():
    from src.agents.answer_validator import parse_verification
    chunk = {"text": "Original fact", "source_title": "a.txt", "source_id": "user_a", "chunk_id": "c1",
             "filename": "a.txt", "source_version": 1, "line_start": 3, "line_end": 3}
    state = {"evidence_chunks": [{"sq_id": "sq_1", "chunks": [chunk]}]}
    payload = {"answer": "A", "verified": True, "failure_type": "none",
               "supporting_evidence": [{"sq_id": "sq_1", "chunk_id": "missing", "filename": "forged.txt"}]}
    invalid = parse_verification(json.dumps(payload), state)
    assert invalid["verified"] is False and invalid["supporting_evidence"] == []
    payload["supporting_evidence"][0]["chunk_id"] = "c1"
    valid = parse_verification(json.dumps(payload), state)["supporting_evidence"][0]
    assert valid["filename"] == "a.txt" and valid["text"] == "Original fact" and valid["line_start"] == 3


def test_document_empty_retrieval_cannot_be_marked_verified():
    from src.agents.answer_validator import parse_verification
    result = parse_verification(json.dumps({"answer": "Invented", "verified": True, "failure_type": "none"}),
                                {"evidence_chunks": []}, require_citations=True)
    assert result["verified"] is False and result["failure_type"] == "insufficient"
