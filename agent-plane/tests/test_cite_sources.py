"""F6a 来源、补查和故障回归。只替换网络，走真实 Hub、缓存、判定、报告。"""

import asyncio
import json
from pathlib import Path
from unittest.mock import Mock
from urllib.parse import parse_qs, urlsplit

import pytest

import citeverify
import worker
from integrations import (
    CallResult,
    DataLevelViolation,
    HttpIntegration,
    IntegrationError,
    IntegrationHub,
)

TITLE = "Learning from graph data"
LINK = "https://example.org/paper"
BIB = f"@article{{k, title={{{TITLE}}}, author={{Lee, C}}, year={{2021}}}}"
SCHOLAR = {
    "search_metadata": {"status": "Success"},
    "organic_results": [
        {
            "title": TITLE,
            "link": LINK,
            "publication_info": {
                "summary": "C Lee, D Yang - Example Journal, 2021 - X"
            },
            "snippet": "should not be cached",
        }
    ],
}
OA_MATCH = {
    "results": [
        {
            "display_name": TITLE,
            "id": "https://openalex.org/W1",
            "publication_year": 2021,
            "authorships": [{"author": {"display_name": "C Lee"}}],
        }
    ]
}


@pytest.fixture
def sources(tmp_path, monkeypatch):
    monkeypatch.setattr(worker, "__file__", str(tmp_path / "agent-plane" / "worker.py"))
    monkeypatch.setattr(worker, "CITE_RATE_LIMIT_SEC", 0)
    monkeypatch.delenv("SERPAPI_API_KEY", raising=False)
    responses = {"crossref": {"message": {"items": []}}, "openalex": {"results": []}}

    async def call(self, tool, args):
        result = responses[self.name]
        if isinstance(result, Exception):
            raise result
        return CallResult(result if isinstance(result, str) else json.dumps(result))

    monkeypatch.setattr(HttpIntegration, "call", call)
    conn = Mock()
    monkeypatch.setattr("http.client.HTTPSConnection", conn)
    response = conn.return_value.getresponse.return_value
    response.status = 200
    response.read.return_value = json.dumps(SCHOLAR).encode()
    hub = IntegrationHub(worker.REGISTRY_PATH)
    sink = worker.EventSink("t-f6", "tr")

    def verify(bib=BIB):
        path = tmp_path / "refs.bib"
        path.write_text(bib)
        return asyncio.run(worker._cite_verify_core(path, hub, sink))

    return verify, responses, conn, sink


def test_scholar_fallback_end_to_end(sources, monkeypatch, caplog):
    verify, _, conn, sink = sources
    key = "only-in-transport"
    monkeypatch.setenv("SERPAPI_API_KEY", key)
    caplog.set_level("INFO")
    result = verify()
    assert result["verified"] == 1
    match = result["verdicts"][0]
    assert match["source"] == "google-scholar" and match["evidence_id"] == LINK
    report = Path(result["report"]).read_text()
    assert "Google Scholar" in report and LINK in report
    assert conn.call_args.args[0] == "serpapi.com"
    method, url = conn.return_value.request.call_args.args
    assert method == "GET" and urlsplit(url).path == "/search.json"
    assert parse_qs(urlsplit(url).query) == {
        "engine": ["google_scholar"],
        "q": [TITLE],
        "num": ["5"],
        "as_vis": ["1"],
        "api_key": [key],
    }
    assert verify()["verified"] == 1
    conn.assert_called_once()
    assert any(e.tool_call.tool_name == "google-scholar" for e in sink.events)
    cached = "".join(p.read_text() for p in worker._cite_cache_dir().glob("*.txt"))
    assert "should not be cached" not in cached
    assert key not in str(sink.events) + cached + report + caplog.text + str(result)


def test_no_key_does_not_query_google_scholar(sources):
    verify, _, conn, _ = sources
    result = verify()
    assert result["fabricated"] == 1  # 两个正常响应均零候选
    report = Path(result["report"]).read_text()
    assert "手动查 Google Scholar" in report
    assert "https://scholar.google.com/scholar?q=Learning+from+graph+data" in report
    conn.assert_not_called()


def test_openalex_match_skips_scholar_and_keeps_source(sources, monkeypatch):
    verify, responses, conn, _ = sources
    monkeypatch.setenv("SERPAPI_API_KEY", "unused-key")
    responses["openalex"] = OA_MATCH
    responses["crossref"] = IntegrationError("HTTP 429")
    result = verify()
    assert result["verified"] == 1
    assert result["verdicts"][0]["source"] == "openalex"
    conn.assert_not_called()


@pytest.mark.parametrize(
    "failure", [IntegrationError("timeout"), "<html>", {"error": "busy"}]
)
def test_partial_failure_does_not_accuse_or_poison_cache(sources, failure):
    verify, responses, _, _ = sources
    responses["openalex"] = failure
    result = verify()
    assert result["unverified"] == 1 and result["fabricated"] == 0
    assert "openalex" in Path(result["report"]).read_text()
    responses["openalex"] = OA_MATCH
    assert verify()["verified"] == 1


def test_all_sources_down_is_unverified(sources):
    verify, responses, _, _ = sources
    responses["crossref"] = responses["openalex"] = IntegrationError("timeout")
    result = verify()
    assert result["unverified"] == 1 and result["fabricated"] == 0


def test_direct_lookup_outage_does_not_abort_batch(sources):
    verify, responses, _, _ = sources
    responses["crossref"] = IntegrationError("HTTP 503")
    responses["openalex"] = OA_MATCH
    result = verify("@article{d, title={Unknown}, doi={10.1/test}}\n" + BIB)
    assert result["total"] == 2 and result["unverified"] == result["verified"] == 1


def test_scholar_cannot_hide_wrong_identifier(sources, monkeypatch):
    verify, responses, _, _ = sources
    monkeypatch.setenv("SERPAPI_API_KEY", "offline-key")
    responses["arxiv-api"] = '<feed xmlns="http://www.w3.org/2005/Atom"/>'
    result = verify(BIB[:-1] + ", archiveprefix={arXiv}, eprint={2101.12345}}")
    assert result["mismatch"] == 1
    assert result["verdicts"][0]["source"] == "google-scholar"
    assert "2101.12345" in result["verdicts"][0]["notes"][0]


@pytest.mark.parametrize("status", [200, 401, 429])
def test_serpapi_failure_is_not_cached_or_leaked(sources, monkeypatch, status):
    verify, _, conn, sink = sources
    monkeypatch.setenv("SERPAPI_API_KEY", "test-only-secret")
    response = conn.return_value.getresponse.return_value
    response.status = status
    response.read.return_value = (
        b'{"search_metadata":{"status":"Error"},"error":"busy"}'
    )
    result = verify()
    assert result["unverified"] == 1 and result["fabricated"] == 0
    assert "test-only-secret" not in str(sink.events) + str(result)
    assert any(
        e.tool_call.tool_name == "google-scholar" and not e.tool_call.success
        for e in sink.events
    )
    response.status = 200
    response.read.return_value = json.dumps(SCHOLAR).encode()
    assert verify()["verified"] == 1


def test_scholar_refuses_private_input(sources):
    _, _, conn, sink = sources
    with pytest.raises(DataLevelViolation):
        asyncio.run(
            IntegrationHub(worker.REGISTRY_PATH).invoke(
                "google-scholar", "search", {"q": "test"}, sink, data_level="L1"
            )
        )
    conn.assert_not_called()


def test_scholar_zero_results_success():
    payload = {
        "search_metadata": {"status": "Success"},
        "search_information": {"organic_results_state": "Fully empty"},
        "error": "No results",
    }
    assert citeverify.parse_google_scholar_items(json.dumps(payload)) == []


def test_scholar_filters_unlinked_citations_and_uses_structured_authors():
    payload = {
        "search_metadata": {"status": "Success"},
        "organic_results": [
            {"title": "Citation only"},
            {
                "title": TITLE,
                "link": LINK,
                "publication_info": {"authors": [{"name": "Carol Lee"}]},
            },
        ],
    }
    assert citeverify.parse_google_scholar_items(json.dumps(payload)) == [
        {"title": TITLE, "link": LINK, "families": ["Lee"], "year": None}
    ]


def test_scholar_recovers_from_failure_of_both_regular_sources(sources, monkeypatch):
    verify, responses, _, _ = sources
    monkeypatch.setenv("SERPAPI_API_KEY", "offline-key")
    responses["crossref"] = responses["openalex"] = IntegrationError("timeout")
    result = verify()
    assert result["verified"] == 1
    assert result["verdicts"][0]["source"] == "google-scholar"


def test_title_without_corroboration_is_not_verified():
    entry = citeverify.RefEntry("k", TITLE, ["Lee"], 2021, "")
    assert (
        citeverify.classify(entry, "openalex", "W1", TITLE, [], None).status
        == "unverified"
    )


def test_cjk_titles_survive_normalization():
    assert citeverify.title_similarity("知识图谱推理研究", "知识图谱推理研究") == 1
    assert citeverify.title_similarity("围棋中的ＡＩ", "地震与ＡＩ") < 0.8
