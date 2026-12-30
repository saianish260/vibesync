"""Audio and subtitle languages per streaming app in India, from JustWatch's public GraphQL API.

JustWatch lists, for every offer (app x title), the audio languages and subtitle languages the app
carries. This is the same data JustWatch shows on its site. Titles or apps that don't list languages
come back with empty lists; VibeSync then says so instead of guessing.
"""
from __future__ import annotations

import json
import re
import unicodedata
import urllib.request

API = "https://apis.justwatch.com/graphql"
QUERY = """
query GetSearchTitles($searchTitlesFilter: TitleFilter!, $country: Country!, $language: Language!, $first: Int!, $filter: OfferFilter!) {
  popularTitles(country: $country, filter: $searchTitlesFilter, first: $first, sortBy: POPULAR, sortRandomSeed: 0) {
    edges { node {
      id objectType
      content(country: $country, language: $language) { title originalReleaseYear originalReleaseDate externalIds { imdbId tmdbId } }
      offers(country: $country, platform: WEB, filter: $filter) {
        monetizationType presentationType audioLanguages subtitleLanguages standardWebURL
        package { clearName technicalName shortName }
      }
    } }
  }
}
"""


def _key(s: str) -> str:
    s = unicodedata.normalize("NFD", str(s or "")).encode("ascii", "ignore").decode().lower()
    return re.sub(r"(.)\1+", r"\1", re.sub(r"[^a-z0-9]", "", s))


def build_request(title: str, kind: str) -> dict:
    return {"operationName": "GetSearchTitles", "query": QUERY,
            "variables": {"first": 8, "country": "IN", "language": "en", "filter": {"bestOnly": False},
                          "searchTitlesFilter": {"searchQuery": title, "includeTitlesWithoutUrl": True,
                                                 "objectTypes": ["SHOW"] if kind == "tv" else ["MOVIE"]}}}


def pick(edges: list, title: str, year: int | None, tmdb_id: int | None) -> dict | None:
    """The search result that is this exact title: same TMDB id, else same name and year (±1)."""
    nodes = [e.get("node") or {} for e in edges or []]
    if tmdb_id:
        for n in nodes:
            ext = ((n.get("content") or {}).get("externalIds") or {})
            if str(ext.get("tmdbId") or "") == str(tmdb_id):
                return n
    want = _key(title.split(":")[0])
    for n in nodes:
        c = n.get("content") or {}
        same = _key(c.get("title", "")) == _key(title) or _key(c.get("title", "").split(":")[0]) == want
        if same and (not year or not c.get("originalReleaseYear") or abs(int(c["originalReleaseYear"]) - int(year)) <= 1):
            return n
    return None


def summarize(node: dict | None) -> dict:
    """{date, apps: [{name, tech, types, audio, subs}]}, one entry per app, languages merged across offers."""
    if not node:
        return {"found": False}
    apps: dict[str, dict] = {}
    for o in node.get("offers") or []:
        pkg = o.get("package") or {}
        name = pkg.get("clearName") or pkg.get("shortName") or ""
        if not name:
            continue
        a = apps.setdefault(name, {"name": name, "tech": pkg.get("technicalName", ""), "types": [], "audio": [], "subs": [], "url": ""})
        # this app's own link to the title (the Watch buttons use it); a streaming offer's link first
        stream = o.get("monetizationType") in ("FLATRATE", "FREE", "ADS")
        if o.get("standardWebURL") and (not a["url"] or (stream and not a.get("_s"))):
            a["url"], a["_s"] = o["standardWebURL"], stream
        for k, src in (("types", [o.get("monetizationType")]), ("audio", o.get("audioLanguages")), ("subs", o.get("subtitleLanguages"))):
            for v in src or []:
                if v and v not in a[k]:
                    a[k].append(v)
    for a in apps.values():
        a.pop("_s", None)
    c = node.get("content") or {}
    return {"found": True, "date": c.get("originalReleaseDate") or "", "year": c.get("originalReleaseYear"), "apps": list(apps.values())}


def fetch_langs(title: str, year: int | None, tmdb_id: int | None, kind: str, timeout: float = 8.0) -> dict:
    req = urllib.request.Request(API, data=json.dumps(build_request(title, kind)).encode(), method="POST",
                                 headers={"Content-Type": "application/json", "User-Agent": "Mozilla/5.0 (VibeSync)",
                                          "Accept-Language": "en-IN,en;q=0.8"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        data = json.loads(r.read().decode("utf-8"))
    edges = (((data.get("data") or {}).get("popularTitles") or {}).get("edges")) or []
    return summarize(pick(edges, title, year, tmdb_id))


_JW_NEW_Q = """query($d: Date!, $f: TitleFilter) {
  newTitles(country: IN, date: $d, first: 100, filter: $f, pageType: NEW, priceDrops: false) {
    edges { node { id objectType
      content(country: IN, language: "en") { title originalReleaseYear externalIds { tmdbId imdbId } posterUrl }
      ... on Season { show { content(country: IN, language: "en") { title originalReleaseYear externalIds { tmdbId imdbId } posterUrl } } }
      offers(country: IN, platform: WEB) { monetizationType audioLanguages package { clearName } }
    } }
  }
}"""


def fetch_latest_telugu_ott(days: int = 21, timeout: float = 10.0) -> list[dict]:
    """Recent titles in India confirmed on JustWatch to stream in Indian OTT with Telugu audio, newest OTT drop first."""
    import datetime
    from concurrent.futures import ThreadPoolExecutor

    today = datetime.date.today()
    min_year = today.year - 1
    headers = {"Content-Type": "application/json", "User-Agent": "Mozilla/5.0 (VibeSync)", "Accept-Language": "en-IN,en;q=0.8"}

    def one_day(offset: int):
        d = (today - datetime.timedelta(days=offset)).isoformat()
        body = json.dumps({"query": _JW_NEW_Q, "variables": {"d": d, "f": {"monetizationTypes": ["FLATRATE", "FREE", "ADS"]}}}).encode()
        req = urllib.request.Request(API, data=body, headers=headers, method="POST")
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                edges = (((json.loads(r.read().decode("utf-8")).get("data") or {}).get("newTitles") or {}).get("edges")) or []
            return d, edges
        except Exception:
            return d, []

    with ThreadPoolExecutor(max_workers=8) as pool:
        day_rows = list(pool.map(one_day, range(days)))

    seen: set[str] = set()
    out: list[dict] = []
    for d, edges in day_rows:
        for edge in edges:
            n = (edge or {}).get("node") or {}
            c = n.get("content") or {}
            show = (n.get("show") or {}).get("content") or {}
            base = show or c
            year = base.get("originalReleaseYear") or c.get("originalReleaseYear") or 0
            if not isinstance(year, int) or year < min_year:
                continue
            offs = [
                o for o in (n.get("offers") or [])
                if o.get("monetizationType") in ("FLATRATE", "FREE", "ADS")
                and "te" in (o.get("audioLanguages") or [])
            ]
            if not offs:
                continue
            title = (base.get("title") or c.get("title") or "").strip()
            if not title or re.search(r"\b(bigg?\s*boss|shark\s*tank|bb\s*jodi)\b", title, re.I):
                continue
            ext = base.get("externalIds") or c.get("externalIds") or {}
            t_raw = str(ext.get("tmdbId") or "")
            tid = t_raw.split(":")[0]
            if not tid.isdigit():
                continue
            kind = "tv" if n.get("objectType") in ("SHOW", "SHOW_SEASON") else "movie"
            key = f"{kind}:{tid}"
            if key in seen:
                continue
            seen.add(key)
            apps = []
            for o in offs:
                nm = ((o.get("package") or {}).get("clearName")) or ""
                if nm and nm not in apps and "channel" not in nm.lower():
                    apps.append(nm)
            if not apps:
                continue
            out.append({
                "kind": kind,
                "tmdb": int(tid),
                "title": title,
                "year": year,
                "date": d,
                "imdb": ext.get("imdbId") or None,
                "apps": apps[:3],
            })
    return out

