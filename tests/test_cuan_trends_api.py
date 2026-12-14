"""Tests for the trend analyst, permission list, and the /api/cuan web API."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from autoclip.cuan import creators, trends
from fastapi.testclient import TestClient


def _item(vid, title, channel, views, likes=0, comments=0, hours_ago=10, tags=None, dur="PT45S"):
    published = (datetime.now(UTC) - timedelta(hours=hours_ago)).strftime("%Y-%m-%dT%H:%M:%SZ")
    return {
        "id": vid,
        "snippet": {
            "title": title,
            "channelId": f"UC{channel}",
            "channelTitle": channel,
            "publishedAt": published,
            "categoryId": "25",
            "tags": tags or [],
        },
        "statistics": {
            "viewCount": str(views),
            "likeCount": str(likes),
            "commentCount": str(comments),
        },
        "contentDetails": {"duration": dur},
    }


def _fake_http(pages: dict[str, dict]) -> httpx.Client:
    def handler(request: httpx.Request) -> httpx.Response:
        endpoint = request.url.path.rsplit("/", 1)[-1]
        assert request.url.params["key"] == "k"
        return httpx.Response(200, json=pages[endpoint])

    return httpx.Client(transport=httpx.MockTransport(handler))


def test_parse_duration():
    assert trends.parse_duration("PT1H2M3S") == 3723
    assert trends.parse_duration("PT45S") == 45
    assert trends.parse_duration("P1DT1S") == 86401
    assert trends.parse_duration("") == 0


def test_most_popular_rank_topics_and_permission():
    items = [
        _item("a", "Timnas menang dramatis", "BolaID", 900_000, 50_000, 3_000, tags=["timnas"]),
        _item("b", "Timnas lolos piala", "Kreator A", 300_000, 30_000, 2_000, tags=["timnas"]),
        _item("c", "Resep rendang", "Masak", 50_000, 500, 10, hours_ago=200),
    ]
    client = trends.YouTubeClient("k", http=_fake_http({"videos": {"items": items}}))
    videos = client.most_popular("ID")
    assert client.quota_used == 1
    allowed = [creators.Creator(name="Kreator A", monetization_allowed=True)]
    report = trends.build_report(videos, allowed, region="ID", quota_used=client.quota_used)
    assert [v.id for v in report.videos][-1] == "c"
    assert [v.id for v in report.permitted()] == ["b"]
    assert "timnas" in [t for t, _ in report.topics]
    md = trends.report_markdown(report)
    assert "Kreator A" in md and "Bisa di-clip" in md


def test_search_costs_100_units():
    pages = {
        "search": {"items": [{"id": {"videoId": "x"}}]},
        "videos": {"items": [_item("x", "Harga beras naik", "Berita", 1000)]},
    }
    client = trends.YouTubeClient("k", http=_fake_http(pages))
    found = client.search_recent("harga beras")
    assert found[0].found_by == "cari: harga beras"
    assert client.quota_used == 101


def test_missing_key_explains():
    with pytest.raises(trends.TrendError, match="AUTOCLIP_YOUTUBE_KEY"):
        trends.YouTubeClient("")


def test_quota_exhausted_message():
    http = httpx.Client(
        transport=httpx.MockTransport(lambda r: httpx.Response(403, text="quotaExceeded"))
    )
    with pytest.raises(trends.TrendError, match="Kuota"):
        trends.YouTubeClient("k", http=http).most_popular()


def test_creator_matching():
    c = creators.Creator(name="Kreator A", channel_id="UC123", handle="@kreatora")
    assert c.matches("UC123", "anything")
    assert c.matches("", "kreatora")
    assert not c.matches("UC999", "Lain")
    creators.upsert(c)
    creators.upsert(creators.Creator(name="kreator a", terms="baru"))
    assert len(creators.load_all()) == 1


# --- web API ---------------------------------------------------------------


@pytest.fixture
def client(autoclip_home, monkeypatch) -> Iterator[TestClient]:
    from autoclip import app as app_module
    from autoclip.app import create_app

    monkeypatch.setenv(app_module.ENV_NO_WORKER, "1")
    with TestClient(create_app()) as test_client:
        yield test_client


def test_page_served(client):
    res = client.get("/cuan")
    assert res.status_code == 200 and "VIDEO_CUAN Studio" in res.text


def test_mode_roundtrip(client):
    res = client.post("/api/cuan/mode", json={"mode": "online", "llm": "anthropic"})
    assert res.json() == {"mode": "online", "online_llm": "anthropic", "offline_llm": "ollama"}
    assert client.post("/api/cuan/mode", json={"mode": "cloud"}).status_code == 400


def test_creators_and_rights_api(client):
    assert (
        client.post("/api/cuan/creators", json={"name": "Kreator A"}).json()[0]["name"]
        == "Kreator A"
    )
    res = client.post(
        "/api/cuan/rights",
        json={
            "source_id": "s1",
            "creator_name": "Kreator A",
            "permission_type": "written_permission",
            "proof": "x",
            "terms": "60s",
            "monetization_allowed": True,
        },
    )
    assert res.json()["issues"] == []
    assert client.get("/api/cuan/rights/s1").json()["creator_name"] == "Kreator A"
    assert client.get("/api/cuan/rights/none").json() is None


def test_file_endpoint_stays_inside_home(client, autoclip_home, tmp_path):
    inside = autoclip_home / "exports" / "a.txt"
    inside.parent.mkdir(parents=True, exist_ok=True)
    inside.write_text("ok")
    assert client.get("/api/cuan/file", params={"path": str(inside)}).text == "ok"
    outside = tmp_path / "secret.txt"
    outside.write_text("no")
    assert client.get("/api/cuan/file", params={"path": str(outside)}).status_code == 404


def test_unknown_job_is_422(client):
    assert client.get("/api/cuan/jobs/nope/scripts").status_code == 422
