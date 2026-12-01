"""Fresh category inventory and bounded, evidence-based revision reconciliation."""
from datetime import datetime
import xml.etree.ElementTree as ET
from urllib.parse import urlsplit

from bs4 import BeautifulSoup

from . import AUTHORITY_POLICY_VERSION, PARSER_VERSION, SOURCE_ADAPTER_VERSION
from .network import FetchError
from .parsing import CATEGORY, HOST, DISCUSSION, safe_url, integrity

DAILY_POLICY = "category-inventory-revision-v1"


def xml(text):
    if "<!DOCTYPE" in text.upper() or "<!ENTITY" in text.upper():
        raise ValueError("XML declarations unsupported")
    return ET.fromstring(text)


def _discussion_id(url):
    if safe_url(url) and urlsplit(url).hostname == "community.pokemon.com":
        match = DISCUSSION.fullmatch(urlsplit(url).path)
        if match:
            return match[1]
    return None


def _revision(value):
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
        return dt.isoformat() if dt.utcoffset() is not None else None
    except (AttributeError, TypeError, ValueError):
        return None


def discover(fetcher, *, max_sources=40, known_urls=(), known_observations=None,
             previous_coverage=None, daily=False, historical_member_ids=()):
    if not 1 <= max_sources <= 200:
        raise ValueError("source bound must be 1..200")
    known = known_observations or {}
    previous = previous_coverage or {}
    urls, errors, surfaces, revisions = {}, [], [], {}
    membership = {}
    landing_urls = {}
    def add(url, surface):
        tid = _discussion_id(url)
        if tid:
            urls.setdefault(tid, url)
            membership.setdefault(tid, set()).add(surface)
            surfaces.append({"id": tid, "surface": surface})
        return tid
    try:
        response, _ = fetcher.get(CATEGORY)
        landing = BeautifulSoup(response.body, "html.parser")
        if not landing.h1 or "TCG Live News & Announcements" not in landing.h1.get_text():
            raise ValueError("CATEGORY_SCHEMA_DRIFT")
        links = landing.select('link[rel="alternate"][type="application/rss+xml"]')
        feeds = [x.get("href") for x in links if x.get("href") == CATEGORY + "/feed.rss"]
        if len(feeds) != 1:
            raise ValueError("RSS_NOT_ADVERTISED")
        try:
            feed, _ = fetcher.get(feeds[0])
            root = xml(feed.body)
            if root.tag != "rss" or root.find("channel") is None:
                raise ValueError("RSS_SCHEMA_DRIFT")
            for item in root.findall("./channel/item"):
                add(item.findtext("link", ""), "rss")
        except (FetchError, ValueError, ET.ParseError) as exc:
            errors.append("RSS: " + str(exc))
        # Category-specific rendered list, not navigation, banners or arbitrary links.
        for a in landing.select("section.MainContent .js-reactFallback .pageBox .linkList a[href], "
                                "section.MainContent noscript .pageBox .linkList a[href]"):
            tid = _discussion_id(a["href"])
            if tid:
                landing_urls[tid] = a["href"]
    except (FetchError, ValueError) as exc:
        errors.append("LANDING: " + str(exc))
    try:
        robots, _ = fetcher.get(HOST + "/robots.txt")
        index_url = HOST + "/sitemapindex.xml"
        if not any(line.strip().lower() == "sitemap: " + index_url.lower() for line in robots.body.splitlines()):
            raise ValueError("SITEMAP_NOT_ADVERTISED")
        response, _ = fetcher.get(index_url)
        index = xml(response.body)
        shards = [n.text for n in index.findall("{*}sitemap/{*}loc")
                  if n.text and n.text.startswith(HOST + "/en-us/sitemap-category-tcg-live-news-announcements-")]
        if not shards or len(shards) > 10:
            raise ValueError("SITEMAP_SHARD_BOUND_OR_SCHEMA")
        for shard in shards:
            response, _ = fetcher.get(shard)
            root = xml(response.body)
            if not root.tag.endswith("urlset"):
                raise ValueError("SITEMAP_SCHEMA_DRIFT")
            for node in root.findall("{*}url"):
                url = node.findtext("{*}loc", "")
                tid = add(url, "sitemap")
                if not tid:
                    raise ValueError("CATEGORY_SITEMAP_MEMBER_INVALID")
                rev = _revision(node.findtext("{*}lastmod"))
                row = {"url": url, "lastmod": rev}
                if tid in revisions and revisions[tid] != row:
                    raise ValueError("CATEGORY_SITEMAP_REVISION_CONFLICT")
                revisions[tid] = row
    except (FetchError, ValueError, ET.ParseError) as exc:
        errors.append("SITEMAP: " + str(exc))
    for tid, url in landing_urls.items():
        add(url, "category_landing")
    # Previously observed genuine members must not disappear silently. A sealed
    # off-category record from the old generic landing crawl is not a member.
    excluded = []
    old_members = set(historical_member_ids) | {str(s.get("id")) for s in previous.get("surfaces", [])
                   if s.get("surface") in {"rss", "sitemap", "category_landing"}}
    by_id = {}
    for url in dict.fromkeys([*known_urls, *known]):
        tid = _discussion_id(url)
        if not tid:
            # Explicit editorial sources retain their original revision recheck.
            if safe_url(url) and urlsplit(url).hostname in {"pokemon.com", "www.pokemon.com"}:
                urls.setdefault("editorial:" + url, url)
            continue
        o = known.get(url)
        if o is not None:
            if not integrity(o):
                raise ValueError("KNOWN_OBSERVATION_INTEGRITY")
            by_id[tid] = o
        if tid in urls:
            surfaces.append({"id": tid, "surface": "known_revision_recheck"})
        elif (not errors and tid not in old_members and o is not None
              and o.get("source_id") == tid
              and o.get("category") and o["category"] != CATEGORY
              and o["category"].startswith(HOST + "/en-us/categories/")
              and o.get("authority") == "AUTHORITY_UNVERIFIED"
              and not o.get("expansion") and not o.get("provisional_identity")):
            excluded.append({"id": tid, "url": url, "category": o["category"],
                             "observation_id": o["observation_id"],
                             "reason": "SEALED_OFF_CATEGORY_NOT_IN_FRESH_INVENTORY"})
        else:
            errors.append("KNOWN_CATEGORY_MEMBERSHIP_MISSING: " + url)
            # Recheck the missing source, but do not claim complete coverage.
            urls.setdefault(tid, url)
    skipped, selected = [], []
    can_skip = (daily and not errors and previous.get("complete") is True
                and previous.get("daily_policy") == DAILY_POLICY)
    for tid, url in urls.items():
        o = by_id.get(tid)
        revision = revisions.get(tid)
        # Fresh sitemap inventory + identical provider revision token, previous
        # complete receipt and sealed explicit non-event only. RSS/new/changed,
        # exact releases, ambiguous events and missing metadata are always read.
        if (can_skip and revision and revision["lastmod"]
                and previous.get("source_revisions", {}).get(tid) == revision
                and revision["url"] == url
                and "rss" not in membership.get(tid, ())
                and o and o.get("canonical_url") == url and o.get("source_id") == tid
                and o.get("category") == CATEGORY and o.get("authority") == "PASS"
                and o.get("state") == "NOT_EXPANSION_EVENT"
                and not o.get("expansion") and not o.get("provisional_identity")
                and o.get("authority_policy_version") == AUTHORITY_POLICY_VERSION
                and o.get("parser_version") == PARSER_VERSION
                and o.get("source_adapter_version") == SOURCE_ADAPTER_VERSION):
            skipped.append({"id": tid, "observation_id": o["observation_id"], **revision})
        else:
            selected.append(url)
    if not urls:
        errors.append("NO_DISCUSSION_URLS: discovery coverage cannot be established")
    if len(selected) > max_sources:
        errors.append("SOURCE_BOUND: remaining URLs require reconciliation in a later run")
    return dict(urls=selected[:max_sources], discovered_count=len(urls),
                coverage_errors=errors, complete=not errors, surfaces=surfaces,
                source_revisions=revisions, daily_policy=DAILY_POLICY if daily else None,
                skipped_unchanged_non_events=skipped, excluded_known_nonmembers=excluded)
