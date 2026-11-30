from types import SimpleNamespace

import pytest

import src.embeddings as embeddings


def test_embedding_uses_its_own_environment_configuration(monkeypatch):
    calls = {}

    class FakeEmbeddings:
        def create(self, **kwargs):
            calls["request"] = kwargs
            return SimpleNamespace(data=[SimpleNamespace(embedding=[0.1, 0.2, 0.3])])

    class FakeClient:
        def __init__(self, **kwargs):
            calls["client"] = kwargs
            self.embeddings = FakeEmbeddings()

    monkeypatch.setattr(embeddings, "OpenAI", FakeClient)
    monkeypatch.setenv("EMBEDDING_API_KEY", "embedding-key")
    monkeypatch.setenv("EMBEDDING_API_BASE", "https://embeddings.example/v1")
    monkeypatch.setenv("EMBEDDING_MODEL", "multilingual-embed")
    monkeypatch.setenv("EMBEDDING_DIMENSION", "3")
    monkeypatch.setenv("MOONSHOT_API_KEY", "chat-only-key")

    vector = embeddings.get_embedding("等待期条款")

    assert vector == [0.1, 0.2, 0.3]
    assert calls["client"] == {
        "api_key": "embedding-key",
        "base_url": "https://embeddings.example/v1",
    }
    assert calls["request"] == {"model": "multilingual-embed", "input": ["等待期条款"]}


def test_embedding_requires_a_dedicated_key_even_when_chat_key_exists(monkeypatch):
    monkeypatch.delenv("EMBEDDING_API_KEY", raising=False)
    monkeypatch.setenv("MOONSHOT_API_KEY", "chat-only-key")

    with pytest.raises(RuntimeError, match="EMBEDDING_API_KEY"):
        embeddings.get_embedding("合同条款")


def test_embedding_accepts_siliconflow_environment_names(monkeypatch):
    calls = {}

    class FakeEmbeddings:
        def create(self, **kwargs):
            calls["request"] = kwargs
            return SimpleNamespace(
                data=[SimpleNamespace(embedding=[0.1] * 1024)]
            )

    class FakeClient:
        def __init__(self, **kwargs):
            calls["client"] = kwargs
            self.embeddings = FakeEmbeddings()

    monkeypatch.setattr(embeddings, "OpenAI", FakeClient)
    monkeypatch.setenv("EMBEDDING_PROVIDER", "siliconflow")
    monkeypatch.setenv("EMBEDDING_API_KEY", "siliconflow-key")
    monkeypatch.setenv("EMBEDDING_BASE_URL", "https://api.siliconflow.cn/v1")
    monkeypatch.setenv("EMBEDDING_MODEL", "BAAI/bge-m3")
    monkeypatch.setenv("EMBEDDING_DIMENSIONS", "1024")
    monkeypatch.delenv("EMBEDDING_API_BASE", raising=False)
    monkeypatch.delenv("EMBEDDING_DIMENSION", raising=False)

    vector = embeddings.get_embedding("保险合同条款")

    assert len(vector) == 1024
    assert calls["client"] == {
        "api_key": "siliconflow-key",
        "base_url": "https://api.siliconflow.cn/v1",
    }
    assert calls["request"] == {
        "model": "BAAI/bge-m3",
        "input": ["保险合同条款"],
    }


def test_siliconflow_provider_supplies_default_base_url(monkeypatch):
    calls = {}

    class FakeEmbeddings:
        def create(self, **_kwargs):
            return SimpleNamespace(data=[SimpleNamespace(embedding=[0.1] * 2)])

    class FakeClient:
        def __init__(self, **kwargs):
            calls["client"] = kwargs
            self.embeddings = FakeEmbeddings()

    monkeypatch.setattr(embeddings, "OpenAI", FakeClient)
    monkeypatch.setenv("EMBEDDING_PROVIDER", "siliconflow")
    monkeypatch.setenv("EMBEDDING_API_KEY", "siliconflow-key")
    monkeypatch.setenv("EMBEDDING_MODEL", "BAAI/bge-m3")
    monkeypatch.setenv("EMBEDDING_DIMENSIONS", "2")
    monkeypatch.delenv("EMBEDDING_API_BASE", raising=False)
    monkeypatch.delenv("EMBEDDING_BASE_URL", raising=False)
    monkeypatch.delenv("EMBEDDING_DIMENSION", raising=False)

    embeddings.get_embedding("等待期")

    assert calls["client"] == {
        "api_key": "siliconflow-key",
        "base_url": "https://api.siliconflow.cn/v1",
    }


def test_embedding_rejects_dimension_mismatch(monkeypatch):
    class FakeEmbeddings:
        def create(self, **_kwargs):
            return SimpleNamespace(data=[SimpleNamespace(embedding=[0.1, 0.2])])

    class FakeClient:
        def __init__(self, **_kwargs):
            self.embeddings = FakeEmbeddings()

    monkeypatch.setattr(embeddings, "OpenAI", FakeClient)
    monkeypatch.setenv("EMBEDDING_API_KEY", "embedding-key")
    monkeypatch.setenv("EMBEDDING_DIMENSION", "3")

    with pytest.raises(RuntimeError, match="returned 2 values"):
        embeddings.get_embedding("合同条款")