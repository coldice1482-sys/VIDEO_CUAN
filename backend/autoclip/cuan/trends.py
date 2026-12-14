"""Trend analyst: what is rising in Indonesia right now, and which of it you may clip.

Data comes from the YouTube Data API v3 with a plain API key (no login):

- ``videos.list?chart=mostPopular&regionCode=ID``: YouTube's own popularity chart
  for Indonesia. Costs 1 quota unit per page of 50. (YouTube removed the Trending
  *page* in July 2025; this API chart is still documented.)
- ``search.list`` for your own keywords, limited to the last N hours. Costs **100
  units per call**. The free quota is 10,000 units a day, so roughly 90 keyword
  searches a day at most. The CLI prints how many units a run used.

Ranking is a transparent heuristic, not a prediction:

    score = 0.7 * log10(views per hour + 1) + 0.3 * min(engagement% , 10)

"views per hour since publish" favours fast risers over old giants, and
engagement ((likes + comments) / views) favours videos people react to.
"""

from __future__ import annotations

import math
import re
from collections import Counter
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime, timedelta

import httpx

from .creators import Creator, find

API = "https://www.googleapis.com/youtube/v3"

#: Quota cost per call (YouTube Data API v3).
COST = {"videos.list": 1, "search.list": 100, "videoCategories.list": 1}

#: Indonesian + English filler words that would otherwise top every topic list.
STOPWORDS = {
    "yang",
    "dan",
    "di",
    "ke",
    "dari",
    "ini",
    "itu",
    "untuk",
    "dengan",
    "pada",
    "adalah",
    "ada",
    "tidak",
    "juga",
    "akan",
    "saat",
    "karena",
    "jadi",
    "bisa",
    "sudah",
    "lagi",
    "aja",
    "aku",
    "kamu",
    "kita",
    "kami",
    "mereka",
    "dia",
    "apa",
    "siapa",
    "kenapa",
    "bagaimana",
    "gimana",
    "jangan",
    "buat",
    "sama",
    "atau",
    "tapi",
    "kalau",
    "kok",
    "sih",
    "nih",
    "deh",
    "dong",
    "ya",
    "yg",
    "full",
    "video",
    "official",
    "live",
    "part",
    "eps",
    "episode",
    "terbaru",
    "2025",
    "2026",
    "the",
    "a",
    "an",
    "of",
    "to",
    "in",
    "on",
    "for",
    "and",
    "is",
    "are",
    "with",
    "vs",
    "ft",
    "feat",
    "shorts",
    "short",
    "new",
    "tv",
    "news",
    "berita",
    "hari",
}

CATEGORY_NAMES = {
    "1": "Film & Animasi", "2": "Otomotif", "10": "Musik", "15": "Hewan",
    "17": "Olahraga", "19": "Travel", "20": "Gaming", "22": "Orang & Blog",
    "23": "Komedi", "24": "Hiburan", "25": "Berita & Politik", "26": "Tips & Gaya",
    "27": "Pendidikan", "28": "Sains & Teknologi",
}  # fmt: skip


class TrendError(RuntimeError):
    pass


@dataclass
class TrendVideo:
    id: str
    title: str
    channel_id: str
    channel_title: str
    published_at: str
    category_id: str = ""
    tags: list[str] = field(default_factory=list)
    views: int = 0
    likes: int = 0
    comments: int = 0
    duration_s: float = 0.0
    found_by: str = "mostPopular"
    score: float = 0.0
    views_per_hour: float = 0.0
    engagement_pct: float = 0.0
    permitted_creator: str = ""
    monetization_allowed: bool = False

    @property
    def url(self) -> str:
        return f"https://www.youtube.com/watch?v={self.id}"

    @property
    def is_short(self) -> bool:
        return 0 < self.duration_s <= 180


@dataclass
class TrendReport:
    generated_at: str
    region: str
    videos: list[TrendVideo]
    topics: list[tuple[str, float]]
    quota_used: int

    def permitted(self) -> list[TrendVideo]:
        return [v for v in self.videos if v.permitted_creator]

    def to_dict(self) -> dict:
        return {
            "generated_at": self.generated_at,
            "region": self.region,
            "quota_used": self.quota_used,
            "topics": [{"topic": t, "weight": round(w, 2)} for t, w in self.topics],
            "videos": [asdict(v) | {"url": v.url, "is_short": v.is_short} for v in self.videos],
        }


# --------------------------------------------------------------------------
# API client
# --------------------------------------------------------------------------


class YouTubeClient:
    def __init__(self, api_key: str, *, http: httpx.Client | None = None) -> None:
        if not api_key:
            raise TrendError(
                "API key YouTube Data belum diisi. Isi AUTOCLIP_YOUTUBE_KEY di .env "
                "atau jalankan `autoclip config set-secret youtube`."
            )
        self.api_key = api_key
        self.http = http or httpx.Client(timeout=30)
        self.quota_used = 0

    def _get(self, endpoint: str, params: dict) -> dict:
        response = self.http.get(f"{API}/{endpoint}", params={**params, "key": self.api_key})
        self.quota_used += COST.get(endpoint.replace("/", ".") + ".list", 1)
        if response.status_code == 403 and "quota" in response.text.lower():
            raise TrendError(
                "Kuota harian YouTube Data API habis. Coba lagi besok (reset 14.00–15.00 WIB)."
            )
        if response.status_code != 200:
            raise TrendError(
                f"YouTube API {endpoint} gagal ({response.status_code}): {response.text[:300]}"
            )
        return response.json()

    def most_popular(
        self, region: str = "ID", *, category: str = "", pages: int = 1
    ) -> list[TrendVideo]:
        params = {
            "part": "snippet,statistics,contentDetails",
            "chart": "mostPopular",
            "regionCode": region,
            "maxResults": 50,
        }
        if category:
            params["videoCategoryId"] = category
        videos: list[TrendVideo] = []
        token = None
        for _ in range(max(1, pages)):
            if token:
                params["pageToken"] = token
            data = self._get("videos", params)
            videos += [parse_video(item, "mostPopular") for item in data.get("items", [])]
            token = data.get("nextPageToken")
            if not token:
                break
        return videos

    def search_recent(
        self, query: str, region: str = "ID", *, hours: int = 48, limit: int = 25
    ) -> list[TrendVideo]:
        after = (datetime.now(UTC) - timedelta(hours=hours)).strftime("%Y-%m-%dT%H:%M:%SZ")
        data = self._get(
            "search",
            {
                "part": "id",
                "q": query,
                "type": "video",
                "order": "viewCount",
                "publishedAfter": after,
                "regionCode": region,
                "relevanceLanguage": "id",
                "maxResults": min(50, limit),
            },
        )
        ids = [i["id"]["videoId"] for i in data.get("items", []) if i.get("id", {}).get("videoId")]
        if not ids:
            return []
        details = self._get(
            "videos", {"part": "snippet,statistics,contentDetails", "id": ",".join(ids)}
        )
        return [parse_video(item, f"cari: {query}") for item in details.get("items", [])]


# --------------------------------------------------------------------------
# Parsing and ranking
# --------------------------------------------------------------------------

_DURATION = re.compile(r"P(?:(\d+)D)?T?(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?")


def parse_duration(iso: str) -> float:
    match = _DURATION.fullmatch(iso or "")
    if not match:
        return 0.0
    d, h, m, s = (int(x) if x else 0 for x in match.groups())
    return float(d * 86400 + h * 3600 + m * 60 + s)


def parse_video(item: dict, found_by: str) -> TrendVideo:
    snippet = item.get("snippet", {})
    stats = item.get("statistics", {})
    return TrendVideo(
        id=item["id"] if isinstance(item.get("id"), str) else item["id"].get("videoId", ""),
        title=snippet.get("title", ""),
        channel_id=snippet.get("channelId", ""),
        channel_title=snippet.get("channelTitle", ""),
        published_at=snippet.get("publishedAt", ""),
        category_id=snippet.get("categoryId", ""),
        tags=snippet.get("tags", []) or [],
        views=int(stats.get("viewCount", 0) or 0),
        likes=int(stats.get("likeCount", 0) or 0),
        comments=int(stats.get("commentCount", 0) or 0),
        duration_s=parse_duration(item.get("contentDetails", {}).get("duration", "")),
        found_by=found_by,
    )


def score_video(video: TrendVideo, now: datetime | None = None) -> TrendVideo:
    now = now or datetime.now(UTC)
    try:
        published = datetime.fromisoformat(video.published_at.replace("Z", "+00:00"))
        hours = max(1.0, (now - published).total_seconds() / 3600)
    except ValueError:
        hours = 24.0
    video.views_per_hour = video.views / hours
    video.engagement_pct = 100 * (video.likes + video.comments) / video.views if video.views else 0
    video.score = 0.7 * math.log10(video.views_per_hour + 1) + 0.3 * min(video.engagement_pct, 10)
    return video


def tokens(text: str) -> list[str]:
    words = re.findall(r"[#\w]+", text.casefold())
    return [
        w.lstrip("#")
        for w in words
        if len(w.lstrip("#")) > 2 and w.lstrip("#") not in STOPWORDS and not w.isdigit()
    ]


def extract_topics(videos: list[TrendVideo], top: int = 15) -> list[tuple[str, float]]:
    """Weight words and tags by the score of the videos they appear in."""
    weights: Counter[str] = Counter()
    for v in videos:
        seen = set(tokens(v.title)) | {
            t.casefold() for t in v.tags if t.casefold() not in STOPWORDS
        }
        for word in seen:
            weights[word] += v.score
    # A topic must appear in at least two videos to count as a trend.
    counts = Counter(
        w for v in videos for w in set(tokens(v.title)) | {t.casefold() for t in v.tags}
    )
    return [(w, s) for w, s in weights.most_common(top * 3) if counts[w] >= 2][:top]


def build_report(
    videos: list[TrendVideo], creators: list[Creator], *, region: str, quota_used: int
) -> TrendReport:
    unique: dict[str, TrendVideo] = {}
    for v in videos:
        unique.setdefault(v.id, v)
    ranked = sorted((score_video(v) for v in unique.values()), key=lambda v: v.score, reverse=True)
    for v in ranked:
        creator = find(v.channel_id, v.channel_title, creators)
        if creator and creator.allows_clipping:
            v.permitted_creator = creator.name
            v.monetization_allowed = creator.monetization_allowed
    return TrendReport(
        generated_at=datetime.now(UTC).isoformat(timespec="seconds"),
        region=region,
        videos=ranked,
        topics=extract_topics(ranked),
        quota_used=quota_used,
    )


def report_markdown(report: TrendReport, *, limit: int = 25, angles: str = "") -> str:
    lines = [
        f"# Laporan tren YouTube — {report.region}",
        f"_Dibuat {report.generated_at} UTC · kuota terpakai {report.quota_used} unit_\n",
        "## Topik yang sedang naik",
        ", ".join(f"**{t}**" for t, _ in report.topics) or "-",
        "\n## Video teratas",
        "| # | Skor | Views/jam | Engage | Format | Judul | Channel | Izin |",
        "|---|---|---|---|---|---|---|---|",
    ]
    for i, v in enumerate(report.videos[:limit], 1):
        izin = (
            f"✅ {v.permitted_creator}"
            + (" (monet)" if v.monetization_allowed else " (tanpa monet)")
            if v.permitted_creator
            else "—"
        )
        lines.append(
            f"| {i} | {v.score:.2f} | {v.views_per_hour:,.0f} | {v.engagement_pct:.1f}% | "
            f"{'Shorts' if v.is_short else 'Panjang'} | [{v.title[:60]}]({v.url}) | "
            f"{v.channel_title} | {izin} |"
        )
    permitted = report.permitted()
    lines.append("\n## Bisa di-clip (ada di daftar izin)")
    if permitted:
        lines += [f"- [{v.title}]({v.url}) — {v.permitted_creator}" for v in permitted[:15]]
    else:
        lines.append(
            "- Tidak ada video tren dari kreator di daftar izin. Bahas topiknya dengan sumber "
            "yang diizinkan atau dengan komentarmu sendiri, **jangan** clip video lain."
        )
    if angles:
        lines += ["\n## Usulan sudut pandang (draf AI, cek ulang)", angles]
    lines.append(
        "\n_Skor = 0,7·log10(views/jam+1) + 0,3·engagement%. Ini heuristik, bukan ramalan viral._"
    )
    return "\n".join(lines) + "\n"


ANGLE_PROMPT = """Kamu analis konten YouTube Indonesia. Dari data tren berikut, usulkan 5 ide video
yang MENAMBAH NILAI (penjelasan, konteks, opini, perbandingan), bukan sekadar re-upload.
Utamakan video dari kreator berlabel IZIN. Untuk tiap ide tulis: judul kerja, sudut pandang,
format (Shorts/panjang), dan sumber klip yang boleh dipakai (hanya yang IZIN, atau "tanpa klip").
Jangan clickbait menyesatkan. Jawab dalam markdown bernomor."""


def angle_prompt_input(report: TrendReport, limit: int = 20) -> str:
    rows = [
        f"- {v.title} | {v.channel_title} | {v.views_per_hour:,.0f} views/jam | "
        f"{'IZIN' if v.permitted_creator else 'tanpa izin'}"
        for v in report.videos[:limit]
    ]
    topics = ", ".join(t for t, _ in report.topics)
    return f"Topik naik: {topics}\n\nVideo:\n" + "\n".join(rows)
