"""Regression of the G3 category leak and daily revision policy."""
from datetime import UTC, datetime
from copy import deepcopy

from test_official_release_observer import (
    Replay, resp, dom, observation, FIXTURES, discovery_replay, STAMP, isolation,
)
from official_release_observer.discovery import discover, DAILY_POLICY
from official_release_observer.parsing import CATEGORY, HOST
from official_release_observer.storage import Store
from official_release_observer import storage
from scripts.tcg_live_provisional_current import historical_outside_catalog

SHARD=HOST+"/en-us/sitemap-category-tcg-live-news-announcements-1-1000.xml"
STAMP_REV="2026-09-16T12:00:00+00:00"


def fixtures():
    a=deepcopy(FIXTURES[0])
    b=deepcopy(FIXTURES[1])
    b["title"]="Maintenance Notice"
    b["body"]="<p>Scheduled maintenance.</p>"
    off=deepcopy(a)
    off.update(discussion_id="4499", canonical_url=HOST+"/en-us/discussion/4499/community-rules",
               title="Community rules", category_url=HOST+"/en-us/categories/welcome-introductions",
               category="Welcome & Introductions")
    return a,b,off


def surfaces(a,b,off,*,lastmod=STAMP_REV,include_b=True):
    replay=discovery_replay()
    u,v,w=[x["canonical_url"] for x in (a,b,off)]
    replay.routes[CATEGORY]=resp('<h1>Pokémon TCG Live News &amp; Announcements</h1>'
        '<link rel="alternate" type="application/rss+xml" href="'+CATEGORY+'/feed.rss">'
        '<section class="MainContent"><div class="DismissMessage InfoMessage"><a href="'+w+'">rules</a></div>'
        '<div class="js-reactFallback"><div class="pageBox"><ul class="linkList"><li><a href="'+u+'">release</a></li></ul></div></div></section>')
    replay.routes[CATEGORY+"/feed.rss"]=resp("<rss><channel><item><link>"+u+"</link></item></channel></rss>")
    entries=[(u,STAMP_REV)]+([(v,lastmod)] if include_b else [])
    replay.routes[SHARD]=resp("<urlset>"+"".join("<url><loc>"+x+"</loc>"+("<lastmod>"+y+"</lastmod>" if y else "")+"</url>" for x,y in entries)+"</urlset>")
    replay.routes.update({x["canonical_url"]:resp(dom(x)) for x in (a,b,off)})
    return replay


def test_global_banner_and_legacy_known_nonmember():
    a,b,off=fixtures()
    o=observation(f=off)
    assert o["category"]!=CATEGORY and o["authority"]=="AUTHORITY_UNVERIFIED"
    r=surfaces(a,b,off)
    old={"complete":False,"surfaces":[{"id":"4499","surface":"landing"}]}
    fresh=discover(r.fetcher(),known_observations={o["canonical_url"]:o},previous_coverage=old,daily=True)
    assert fresh["complete"] and fresh["discovered_count"]==2
    assert o["canonical_url"] not in fresh["urls"]
    assert fresh["excluded_known_nonmembers"][0]["observation_id"]==o["observation_id"]
    assert all(x["id"]!="4499" for x in fresh["surfaces"])
    # A genuine category signal for the same ID cannot be ignored.
    r=surfaces(a,b,off)
    r.routes[CATEGORY+"/feed.rss"]=resp("<rss><channel><item><link>"+o["canonical_url"]+"</link></item></channel></rss>")
    genuine=discover(r.fetcher(),known_observations={o["canonical_url"]:o},previous_coverage=old,daily=True)
    assert o["canonical_url"] in genuine["urls"] and not genuine["excluded_known_nonmembers"]


def test_revision_reuse_only_sealed_explicit_non_event(tmp_path,monkeypatch):
    a,b,off=fixtures()
    known={x["canonical_url"]:observation(f=x) for x in (a,b)}
    assert known[b["canonical_url"]]["state"]=="NOT_EXPANSION_EVENT"
    r=surfaces(a,b,off); f=r.fetcher()
    first=discover(f,daily=True)
    for url in first["urls"]: f.get(url)
    baseline=f.requests
    monkeypatch.setattr(storage,"ROOT",tmp_path/"observer")
    store=Store()
    store.save(list(known.values()),first,STAMP)
    old=store.receipts()[-1]["coverage"]
    assert old["daily_policy"]==DAILY_POLICY
    r=surfaces(a,b,off); f=r.fetcher()
    second=discover(f,daily=True,known_observations=store.latest(),previous_coverage=old)
    for url in second["urls"]: f.get(url)
    assert second["complete"] and second["urls"]==[a["canonical_url"]]
    assert len(second["skipped_unchanged_non_events"])==1
    assert f.requests==baseline-1
    for changed in ("2026-09-17T12:00:00+00:00",None):
        r=surfaces(a,b,off,lastmod=changed)
        result=discover(r.fetcher(),daily=True,known_observations=store.latest(),previous_coverage=old)
        assert b["canonical_url"] in result["urls"] and not result["skipped_unchanged_non_events"]
    r=surfaces(a,b,off,include_b=False)
    missing=discover(r.fetcher(),daily=True,known_observations=store.latest(),previous_coverage=old)
    assert not missing["complete"] and "KNOWN_CATEGORY_MEMBERSHIP_MISSING" in missing["coverage_errors"][0]
    r=surfaces(a,b,off)
    incomplete=discover(r.fetcher(),daily=True,known_observations=store.latest(),previous_coverage={**old,"complete":False})
    assert b["canonical_url"] in incomplete["urls"]


def test_relevant_unverified_never_revision_skipped():
    a,b,off=fixtures()
    r=surfaces(a,b,off)
    prior=discover(r.fetcher(),daily=True)
    invalid=observation(dom(b).replace("Role_Administrator","Role_Member"),f=b)
    assert invalid["authority"]=="AUTHORITY_UNVERIFIED"
    r=surfaces(a,b,off)
    result=discover(r.fetcher(),daily=True,known_observations={b["canonical_url"]:invalid},previous_coverage=prior)
    assert b["canonical_url"] in result["urls"] and not result["skipped_unchanged_non_events"]


def test_historical_conflict_scope_is_not_new_boundary(tmp_path,monkeypatch):
    a,_,_=fixtures()
    # Deliberately conflicting UTC/weekday in a sealed pre-catalog observation.
    a["body"]=a["body"].replace("September 15, 2026","September 15, 2024")
    a["published_at"]="2024-09-10T12:00:00Z"
    a["edit_label"]="Edited May 7, 2025 9:29PM by TPCi_Example."
    o=observation(f=a)
    assert o["expansion"] and o["state"]!="EXACT"
    monkeypatch.setattr(storage,"ROOT",tmp_path/"observer")
    store=Store()
    result=store.save([o],{"complete":True},STAMP)
    c=result["candidates"][0]
    assert historical_outside_catalog(c,datetime(2026,5,21,17,tzinfo=UTC))
    assert not historical_outside_catalog(c,datetime(2025,5,7,17,tzinfo=UTC))
