"""End-to-end synthetic rollover and RAW recovery; no HTTP or real OneDrive."""
from datetime import UTC, datetime
import json
from pathlib import Path
import shutil

from test_limitless_api_acquisition_pipeline import _details
from scripts import tcg_live_daily as daily
from scripts import tcg_live_latest_completed_job as completed
from storage.tcg_private_current import latest_current, sha
from storage.tcg_private_set_layout import latest_completed, FILES
from sources.limitless.tournament_api.object_store import validate_local_run_evidence

REPO = Path(__file__).resolve().parents[1]
FIRST = datetime(2026,11,26,12,tzinfo=UTC)
SECOND = datetime(2026,11,30,12,tzinfo=UTC)
BOUNDARY = "2026-11-28T17:00:00Z"


class Client:
    def __init__(self):
        self.calls=[]
        self.rate_limit_observations=()
        self.network_attempt_count=0
        self.details={}
        for tid, date in (("t-old","2026-10-20T12:00:00Z"),
                          ("t-current","2026-11-12T12:00:00Z"),
                          ("t-new","2026-11-29T12:00:00Z")):
            row=_details(tid,date,players=3)
            row.update(game="PTCG",platform="PTCGL")
            row["phases"][0]["rounds"]=24
            self.details[tid]=row

    def list_tournaments(self,**kwargs):
        self.calls.append(("discovery",None))
        return list(self.details.values())

    def get_tournament_details(self,tid,**kwargs):
        self.calls.append(("details",tid))
        return self.details[tid]

    def get_tournament_standings(self,tid,**kwargs):
        self.calls.append(("standings",tid))
        return [{"player":f"p{i}","placing":i,
                 "record":{"wins":8,"losses":8,"ties":0},
                 "decklist":{"cards":[]},"deck":{"id":f"deck-{i}","name":f"Deck {i}"},
                 "drop":None} for i in (1,2,3)]

    def get_tournament_pairings(self,tid,**kwargs):
        self.calls.append(("pairings",tid))
        return [{"phase":1,"round":i,"table":1,"player1":f"p{a}",
                 "player2":f"p{b}","winner":f"p{a}"} for i,(a,b) in enumerate(((1,2),(2,3),(3,1))*8,1)]


def catalog(path, rollover):
    version="fixture-v2" if rollover else "fixture-v1"
    rows=[("S0","Old set","2026-10-01T17:00:00Z","2026-11-05T17:00:00Z"),
          ("S1","Current set","2026-11-05T17:00:00Z",BOUNDARY if rollover else None)]
    if rollover:
        rows.append(("S2","New set",BOUNDARY,None))
    payload={"catalog_version":version,"source":"synthetic QA",
        "releases":[{"code":c,"name":n,"release_datetime":s,"next_release_datetime":e,
                     "is_current":e is None,"source":"synthetic QA","catalog_version":version}
                    for c,n,s,e in rows]}
    path.write_text(json.dumps(payload),encoding="utf-8")


def test_full_rollover_and_recover_missing_acquisition(tmp_path,monkeypatch):
    repo=tmp_path/"fixture-repo"
    (repo/"config").mkdir(parents=True)
    (repo/"data/reference").mkdir(parents=True)
    shutil.copyfile(REPO/"config/tcg.yaml",repo/"config/tcg.yaml")
    catalog_path=repo/"data/reference/ptcg_live_windows.json"
    catalog(catalog_path,False)
    monkeypatch.chdir(repo)
    monkeypatch.setattr(daily,"_git_revision",lambda root:"fixture-revision")
    monkeypatch.setattr(completed,"_git_revision",lambda root:"fixture-revision")
    monkeypatch.setattr(daily,"_catalog_for_current",lambda repo,job,catalog,*a:(catalog,False))
    sandbox=tmp_path/"sandbox"
    first=daily.run_daily(repo_root=repo,work_root=tmp_path/"work",sandbox_root=sandbox,
                          acquisition_started_at=FIRST,client=Client())
    assert first["completed"]["action"]=="published_private"
    assert first["current"]["action"]=="published_current"
    ranking=sandbox/"ranking"
    old_completed,old_m=latest_completed(ranking)
    old_current,cur_m=latest_current(ranking)
    assert old_m["set"]["code"]=="S0" and cur_m["set"]["code"]=="S1"
    before={p:sha(p) for d in (old_completed,old_current) for p in (d/x for x in FILES.values())}
    # Simulate lost acquisition index, retaining old bytes for forensic evidence.
    acquisition=sandbox/"raw/acquisition"
    acquisition.rename(sandbox/"raw/acquisition-quarantine")
    catalog(catalog_path,True)
    client=Client()
    second=daily.run_daily(repo_root=repo,work_root=tmp_path/"work",sandbox_root=sandbox,
                           acquisition_started_at=SECOND,client=client)
    assert second["completed"]["action"]=="published_private"
    assert second["current"]["action"]=="published_current"
    final,final_m=latest_completed(ranking)
    latest,latest_m=latest_current(ranking)
    assert final_m["set"]["code"]=="S1"
    assert final_m["snapshot"]["collection_window"]["end"]==BOUNDARY
    assert latest_m["set"]["code"]=="S2"
    assert latest_m["window"]["start"]==BOUNDARY
    assert all(sha(p)==digest for p,digest in before.items())
    rid=second["completed"]["canonical_live_run_id"]
    finalized=validate_local_run_evidence(acquisition,rid)
    assert finalized["scope"]["set_code"]=="S1"
    assert finalized["scope"]["end"]==BOUNDARY
    assert finalized["run_id"]!=cur_m["raw_run_id"]
    diag=json.loads((acquisition/"runs"/rid/"diagnostics.json").read_text())
    assert diag["tournaments_stable_reused"]==1
    assert not any(tid=="t-current" for name,tid in client.calls if name!="discovery")
    assert validate_local_run_evidence(acquisition,cur_m["raw_run_id"])["scope"]["end"]==cur_m["window"]["end"]


def test_receipted_temp_and_bound_stage_run_without_canonical_publication(tmp_path,monkeypatch):
    from test_official_release_observer import observation
    from official_release_observer import storage as observer_storage
    from official_release_observer.parsing import stable, sha as observer_sha
    from html import escape
    repo=tmp_path/"fixture-repo"
    (repo/"config").mkdir(parents=True)
    (repo/"data/reference").mkdir(parents=True)
    shutil.copyfile(REPO/"config/tcg.yaml",repo/"config/tcg.yaml")
    catalog_path=repo/"data/reference/ptcg_live_windows.json"
    # Historical synthetic catalog before the receipted Celebration event.
    base=json.loads((REPO/"data/reference/ptcg_live_windows.json").read_text(encoding="utf-8"))
    base["releases"]=base["releases"][:2]
    base["releases"][-1].update(next_release_datetime=None,is_current=True)
    catalog_path.write_text(json.dumps(base),encoding="utf-8")
    initial=sha(catalog_path)
    monkeypatch.chdir(repo)
    monkeypatch.setattr(daily,"_git_revision",lambda root:"fixture-revision")
    monkeypatch.setattr(observer_storage,"ROOT",tmp_path/"observer")
    store=observer_storage.Store()
    observed=observation()
    report=store.save([observed],{"complete":True,"coverage_errors":[]},
                      "2026-09-17T12:00:00Z")
    review=store.root/"reviews"/(observer_sha(stable(report))+".json")
    client=Client()
    t=client.details["t-current"]
    t["date"]="2026-09-16T12:00:00Z"
    client.details={"t-current":t}
    sandbox=tmp_path/"sandbox"
    first=daily.run_daily(repo_root=repo,work_root=tmp_path/"work",sandbox_root=sandbox,
        acquisition_started_at=datetime(2026,9,17,13,tzinfo=UTC),observer_report=review,client=client)
    assert first["current"]["action"]=="PROVISIONAL_RESULT_ONLY"
    assert first["current"]["window"]["code"].startswith("TMP-PTCGL-")
    assert first["completed"]["action"]=="HOLD_PROVISIONAL_BOUNDARY"
    reference=tmp_path/"cards.html"
    reference.write_text('<a href="/cards/30C">'+escape(observed["expansion"])+' 30C</a>',encoding="utf-8")
    client.calls.clear()
    second=daily.run_daily(repo_root=repo,work_root=tmp_path/"work",sandbox_root=sandbox,
        acquisition_started_at=datetime(2026,9,20,13,tzinfo=UTC),observer_report=review,
        cards_html=reference,client=client)
    assert second["current"]["action"]=="PROVISIONAL_RESULT_ONLY"
    assert second["current"]["window"]["code"]=="30C"
    assert second["current"]["evidence"]["metrics"]["tournaments_stable_reused"]==1
    assert latest_current(sandbox/"ranking") is None
    assert latest_completed(sandbox/"ranking") is None
    assert (sandbox/"backup").exists()  # known-stage RAW is retained even on a provisional boundary
    assert first["known_observation"]["action"]=="STAGED_KNOWN_OBSERVATION"
    assert first["completed"]["candidate"]["action"]=="NO_ELIGIBLE_DATA"
    assert second["known_observation"]["action"]=="STAGED_KNOWN_OBSERVATION"
    assert sha(catalog_path)==initial


def test_observer_hold_preserves_prior_pointer_and_real_staged_replay(tmp_path,monkeypatch):
    repo=tmp_path/"repo"
    (repo/"config").mkdir(parents=True)
    (repo/"data/reference").mkdir(parents=True)
    shutil.copyfile(REPO/"config/tcg.yaml",repo/"config/tcg.yaml")
    catalog_path=repo/"data/reference/ptcg_live_windows.json"
    catalog(catalog_path,False)
    monkeypatch.chdir(repo)
    monkeypatch.setattr(daily,"_git_revision",lambda root:"fixture-revision")
    monkeypatch.setattr(completed,"_git_revision",lambda root:"fixture-revision")
    monkeypatch.setattr(daily,"_catalog_for_current",lambda repo,job,catalog,*a:(catalog,False))
    sandbox=tmp_path/"sandbox"
    work=tmp_path/"work"
    daily.run_daily(repo_root=repo,work_root=work,sandbox_root=sandbox,
                    acquisition_started_at=FIRST,client=Client())
    pointer=sandbox/"ranking/current/standard/latest.json"
    before=sha(pointer)
    previous=latest_current(sandbox/"ranking")
    completed_before=latest_completed(sandbox/"ranking")
    def failed(repo,job,catalog,*args):
        stage=json.loads((job/"known-stage.json").read_text())
        assert stage["action"]=="STAGED_KNOWN_OBSERVATION"
        assert not (job/"current/bundle").exists()
        assert sha(pointer)==before
        raise daily.ProvisionalGateError("fixture relevant source failure")
    monkeypatch.setattr(daily,"_catalog_for_current",failed)
    client=Client()
    report=daily.run_daily(repo_root=repo,work_root=work,sandbox_root=sandbox,
                           acquisition_started_at=SECOND,client=client)
    staged=report["current"]["staged"]
    assert report["observer"]["status"]=="HOLD"
    assert staged["evidence"]["replay_network_calls"]==0
    assert staged["evidence"]["metrics"]["tournaments_stable_reused"]>=1
    assert (sandbox/"backup"/(staged["run_id"]+".zip")).is_file()
    assert sha(pointer)==before and latest_current(sandbox/"ranking")==previous
    assert latest_completed(sandbox/"ranking")==completed_before
    assert sum(name=="discovery" for name,_ in client.calls)==1


def test_new_boundary_splits_staged_observation_and_reuses_stable_payloads(tmp_path,monkeypatch):
    from test_official_release_observer import observation
    from official_release_observer import storage as observer_storage
    from official_release_observer.parsing import stable, sha as observer_sha
    repo=tmp_path/"repo"
    (repo/"config").mkdir(parents=True)
    (repo/"data/reference").mkdir(parents=True)
    shutil.copyfile(REPO/"config/tcg.yaml",repo/"config/tcg.yaml")
    catalog_path=repo/"data/reference/ptcg_live_windows.json"
    base=json.loads((REPO/"data/reference/ptcg_live_windows.json").read_text())
    base["releases"]=base["releases"][:2]
    base["releases"][-1].update(next_release_datetime=None,is_current=True)
    catalog_path.write_text(json.dumps(base),encoding="utf-8")
    initial=sha(catalog_path)
    monkeypatch.chdir(repo)
    monkeypatch.setattr(daily,"_git_revision",lambda root:"fixture-revision")
    monkeypatch.setattr(observer_storage,"ROOT",tmp_path/"observer")
    store=observer_storage.Store()
    observed=observation()
    review_data=store.save([observed],{"complete":True,"coverage_errors":[]},"2026-09-17T12:00:00Z")
    review=store.root/"reviews"/(observer_sha(stable(review_data))+".json")
    client=Client()
    old=client.details["t-current"]
    new=client.details["t-new"]
    old["date"]="2026-09-15T16:59:59Z"
    new["date"]="2026-09-15T17:00:00Z"
    client.details={"t-current":old,"t-new":new}
    sandbox=tmp_path/"sandbox"
    work=tmp_path/"work"
    report=daily.run_daily(repo_root=repo,work_root=work,sandbox_root=sandbox,
        acquisition_started_at=datetime(2026,9,20,13,tzinfo=UTC),observer_report=review,client=client)
    assert report["observer"]["status"]=="NEW_BOUNDARY_PROVISIONAL"
    known=report["known_observation"]
    closed=report["completed"]["candidate"]
    opened=report["current"]
    assert known["action"]=="STAGED_KNOWN_OBSERVATION"
    assert closed["action"]=="PROVISIONAL_COMPLETED_RESULT_ONLY"
    assert opened["action"]=="PROVISIONAL_RESULT_ONLY"
    assert closed["window"]["end"]==opened["window"]["start"]=="2026-09-15T17:00:00Z"
    raw=work/"provisional-raw/acquisition"
    km=validate_local_run_evidence(sandbox/"raw/acquisition",known["run_id"])
    cm=validate_local_run_evidence(raw,closed["run_id"])
    nm=validate_local_run_evidence(raw,opened["run_id"])
    assert len({km["run_id"],cm["run_id"],nm["run_id"]})==3
    assert cm["selection"]["tournament_ids"]==["t-current"]
    assert nm["selection"]["tournament_ids"]==["t-new"]
    refs=lambda m:{(r["tournament_id"],r["payload_type"]):r["sha256"]
                   for r in m["raw"]["snapshot_refs"] if r["tournament_id"]}
    assert refs(km)=={**refs(cm),**refs(nm)}
    assert closed["evidence"]["metrics"]["tournaments_stable_reused"]==1
    assert opened["evidence"]["metrics"]["tournaments_stable_reused"]==1
    assert sum(name=="discovery" for name,_ in client.calls)==3
    assert all(client.calls.count((name,tid))==1 for name in ("details","standings","pairings") for tid in client.details)
    assert all(x["evidence"]["replay_network_calls"]==0 for x in (known,closed,opened))
    assert latest_current(sandbox/"ranking") is None
    assert latest_completed(sandbox/"ranking") is None
    assert sha(catalog_path)==initial
