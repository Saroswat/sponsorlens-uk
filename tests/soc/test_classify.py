from datetime import UTC, datetime

import pytest

from sponsorlens.soc.classify import classify_soc
from sponsorlens.soc.embeddings import compute_index_embeddings
from sponsorlens.soc.ingest import ingest_coding_index
from sponsorlens.soc.retrieval import clear_soc_cache
from tests.agent.test_loop import FakeClient, text_response
from tests.soc.test_retrieval import FakeEmbedder

NOW = datetime(2026, 11, 28, tzinfo=UTC)


@pytest.fixture
def loaded(session_factory, fixtures_dir):
    clear_soc_cache()
    with session_factory() as s:
        ingest_coding_index(
            s, fixtures_dir / "soc_coding_index_sample.xlsx", source_url="x", retrieved_at=NOW
        )
        compute_index_embeddings(s, FakeEmbedder())
    yield session_factory
    clear_soc_cache()


def picks(*items, note=None):
    return {
        "candidates": [
            {"soc_code": c, "title": "x", "confidence": conf, "reason": f"because {c}"}
            for c, conf in items
        ],
        "note": note,
    }


def run(factory, client, title="Project Manager", duties="Deliver IT and software projects"):
    with factory() as s:
        return classify_soc(
            title, duties, session=s, embedder=FakeEmbedder(), client=client, model="m"
        )


def test_top_three_sorted_with_official_titles(loaded):
    client = FakeClient(
        [text_response(picks(("2455", 0.2), ("2131", 0.85), ("2440", 0.3), ("2127", 0.1)))]
    )
    r = run(loaded, client)
    assert [p.soc_code for p in r.candidates] == ["2131", "2440", "2455"]
    assert r.candidates[0].title == "IT project managers"
    assert not r.low_confidence
    assert r.usage["input_tokens"] == 1000

    req = client.calls[0]
    assert req["output_config"]["effort"] == "low"
    assert req["output_config"]["format"]["type"] == "json_schema"
    assert req["fallbacks"] == "default"
    assert "tools" not in req
    prompt = req["messages"][0]["content"]
    assert "<duties>" in prompt and "2131 IT project managers" in prompt


def test_codes_outside_candidates_are_dropped(loaded):
    client = FakeClient([text_response(picks(("9999", 0.9), ("2131", 0.7)))])
    r = run(loaded, client)
    assert [p.soc_code for p in r.candidates] == ["2131"]


def test_all_invalid_codes_trigger_one_retry(loaded):
    client = FakeClient([text_response(picks(("9999", 0.9))), text_response(picks(("2131", 0.8)))])
    r = run(loaded, client)
    assert [p.soc_code for p in r.candidates] == ["2131"]
    assert len(client.calls) == 2


def test_bad_json_retries_then_gives_up(loaded):
    client = FakeClient([text_response("nope"), text_response("still nope")])
    r = run(loaded, client)
    assert r.candidates == [] and r.low_confidence


def test_low_confidence_flag(loaded):
    client = FakeClient(
        [text_response(picks(("2131", 0.35), ("2440", 0.3), note="Duties too vague"))]
    )
    r = run(loaded, client)
    assert r.low_confidence
    assert r.note == "Duties too vague"


def test_no_candidates_means_no_model_call(loaded):
    client = FakeClient([])
    r = run(loaded, client, title="", duties="")
    assert r.candidates == [] and r.low_confidence
    assert client.calls == []
