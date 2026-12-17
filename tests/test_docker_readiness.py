"""Offline tests for single-container SPA hosting, container auth switch, and cross-platform path mapping."""
from __future__ import annotations

import json
from pathlib import Path

from fastapi import FastAPI
from fastapi.testclient import TestClient
import numpy as np
import pytest

from backend.app import app, mount_frontend
from backend.auth_store import AuthSettings
from src.knowledge import embedding
from src.knowledge.profile import load_or_build_profile
from src.knowledge.store import KnowledgeStore
from src.knowledge.web_search import _is_loopback_url
from src.paths import PROJECT_ROOT, resolve_runtime_path
import src.paths as paths_mod
from src.runtime.system import retriever_from_snapshot
from src.runtime.system_store import SystemStore, fingerprint


def test_mount_frontend_serves_assets_and_spa_fallback(tmp_path, monkeypatch):
    dist = tmp_path / "dist"
    (dist / "assets").mkdir(parents=True)
    (dist / "index.html").write_text("<html><body>SPA_INDEX</body></html>", encoding="utf-8")
    (dist / "assets" / "app.js").write_text("console.log('ok');", encoding="utf-8")

    local_app = FastAPI()

    @local_app.get("/api/v1/health")
    def health():
        return {"status": "ok"}

    monkeypatch.setenv("MAQA_SERVE_FRONTEND", "0")
    assert mount_frontend(local_app, dist) is False

    monkeypatch.delenv("MAQA_SERVE_FRONTEND", raising=False)
    assert mount_frontend(local_app, dist) is True

    with TestClient(local_app) as client:
        root = client.get("/")
        assert root.status_code == 200
        assert "SPA_INDEX" in root.text
        assert "no-cache" in root.headers.get("cache-control", "")

        spa = client.get("/systems/sys_123")
        assert spa.status_code == 200
        assert "SPA_INDEX" in spa.text

        asset = client.get("/assets/app.js")
        assert asset.status_code == 200
        assert "console.log" in asset.text

        assert client.get("/assets/missing.js").status_code == 404
        assert client.get("/api/v1/health").json() == {"status": "ok"}
        assert client.get("/api/v1/nonexistent").status_code == 404


def test_local_container_access_switch_and_enterprise_strictness(tmp_path, monkeypatch):
    for key, name in [("RUN_DB_PATH", "runs.sqlite3"), ("SYSTEMS_DIR", "systems"), ("KNOWLEDGE_DIR", "knowledge")]:
        monkeypatch.setenv(f"MAQA_{key}", str(tmp_path / name))
    monkeypatch.setenv("MAQA_AUTH_MODE", "local-demo")
    monkeypatch.delenv("MAQA_LOCAL_ALLOW_CONTAINER_ACCESS", raising=False)

    with TestClient(app, base_url="http://localhost:8100", client=("172.17.0.1", 50000)) as blocked:
        assert blocked.get("/api/v1/health").status_code == 403

    monkeypatch.setenv("MAQA_LOCAL_ALLOW_CONTAINER_ACCESS", "1")
    with TestClient(app, base_url="http://localhost:8100", client=("::ffff:172.17.0.1", 50000)) as allowed:
        assert allowed.get("/api/v1/health").status_code == 200
        login = allowed.post(
            "/api/v1/auth/login",
            headers={"Origin": "http://localhost:8100"},
            json={"username": "admin", "password": "admin123"},
        )
        assert login.status_code == 200

    with TestClient(app, base_url="http://localhost:8100", client=("8.8.8.8", 50000)) as public_ip:
        assert public_ip.get("/api/v1/health").status_code == 403

    with TestClient(app, base_url="http://evil.example:8100", client=("172.17.0.1", 50000)) as bad_host:
        assert bad_host.get("/api/v1/health").status_code == 403

    monkeypatch.setenv("MAQA_AUTH_MODE", "enterprise")
    monkeypatch.setenv("MAQA_AUTH_ORIGIN", "https://qa.example.com")
    settings = AuthSettings.from_environment()
    assert settings.enterprise is True
    assert settings.allow_private_clients is False


def test_cross_platform_path_mapping_and_legacy_windows_release(tmp_path, monkeypatch):
    real_project_root = PROJECT_ROOT
    monkeypatch.setattr(paths_mod, "PROJECT_ROOT", tmp_path)
    knowledge_dir = tmp_path / "data" / "knowledge"
    systems_dir = tmp_path / "data" / "systems"
    monkeypatch.setenv("MAQA_KNOWLEDGE_DIR", str(knowledge_dir))
    monkeypatch.setenv("MAQA_SYSTEMS_DIR", str(systems_dir))

    mapped = resolve_runtime_path(
        r"C:\Users\Alice\schoolwork\fashion-qa\data\knowledge\user_abc\1\corpus.json",
        kind="knowledge",
    )
    assert mapped == knowledge_dir.resolve() / "user_abc" / "1" / "corpus.json"

    mapped_rel = resolve_runtime_path("data/knowledge/user_abc/1/index.json", kind="knowledge")
    assert mapped_rel == knowledge_dir.resolve() / "user_abc" / "1" / "index.json"

    with pytest.raises(ValueError):
        resolve_runtime_path("data/knowledge/../../secret.txt", kind="knowledge")

    knowledge = KnowledgeStore()
    imported = knowledge.import_files("local", "面料资料", [("fabric.md", b"# MF-100\n100% Cotton 180gsm.")])
    source_id = imported["source_id"]

    # Build a deterministic local embedding index (mocked) so vector_path is also exercised.
    monkeypatch.setenv("DEEPSEEK_BASE_URL", "https://example.maas.aliyuncs.com/compatible-mode/v1")
    monkeypatch.setenv("DEEPSEEK_API_KEY", "sk-test")

    def fake_encode(texts, _text_type, usage=None, remaining=None):
        rows = np.ones((len(texts), embedding.DIMENSION), dtype=np.float32)
        rows /= np.linalg.norm(rows, axis=1, keepdims=True)
        return rows

    monkeypatch.setattr(embedding, "encode", fake_encode)
    snapshot = knowledge.resolve("local", source_id, 1)
    assert not Path(snapshot["resolved_path"]).is_absolute()
    assert Path(snapshot["resolved_path"]).as_posix().endswith(f"data/knowledge/{source_id}/1/corpus.json")

    from src.knowledge.store import retriever_from_corpus_snapshot

    index = embedding.prepare_index(knowledge.root / "embeddings", retriever_from_corpus_snapshot(snapshot))
    assert not Path(index["vector_path"]).is_absolute()

    systems = SystemStore()
    created = systems.create({
        "name": "便携测试系统",
        "description": "",
        "workflow_id": "multi_hop_qa_fixed",
        "source_id": source_id,
        "source_version": 1,
        "retrieval_mode": "hybrid",
    })
    release = systems.publish(created["system_id"], 1)
    rel_source = release["snapshot"]["source"]
    assert not Path(rel_source["resolved_path"]).is_absolute()
    assert not Path(rel_source["embedding_index"]["vector_path"]).is_absolute()

    # Simulate a historical Windows-absolute release row from another machine (preserving its config_sha256).
    legacy_doc = json.loads(json.dumps(release))
    legacy_source = legacy_doc["snapshot"]["source"]
    legacy_source["resolved_path"] = rf"C:\Users\OldUser\fashion-qa\data\knowledge\{source_id}\1\corpus.json"
    legacy_source["index_path"] = rf"C:\Users\OldUser\fashion-qa\data\knowledge\{source_id}\1\index.json"
    legacy_vec_rel = Path(rel_source["embedding_index"]["vector_path"]).as_posix().split("data/knowledge/", 1)[1]
    legacy_source["embedding_index"]["vector_path"] = (
        rf"C:\Users\OldUser\fashion-qa\data\knowledge\{legacy_vec_rel.replace('/', chr(92))}"
    )
    legacy_doc["snapshot"]["config_sha256"] = fingerprint(legacy_doc["snapshot"])

    with systems.connection() as db:
        db.execute(
            "UPDATE releases SET document=? WHERE system_id=? AND version=1",
            (json.dumps(legacy_doc, ensure_ascii=False), created["system_id"]),
        )

    loaded = systems.run_snapshot(created["system_id"], "v1")
    retriever = retriever_from_snapshot(loaded)
    assert retriever.search("Cotton")
    assert load_or_build_profile(loaded["source"]) is not None
    assert (real_project_root / "system-design" / "systems" / "default.json").exists()


def test_searxng_internal_hosts_bypass_proxy():
    assert _is_loopback_url("http://127.0.0.1:8080") is True
    assert _is_loopback_url("http://searxng:8080") is True
    assert _is_loopback_url("http://host.docker.internal:8080") is True
    assert _is_loopback_url("http://172.18.0.2:8080") is True
    assert _is_loopback_url("https://example.com") is False
