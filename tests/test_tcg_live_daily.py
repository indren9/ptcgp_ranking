from datetime import UTC, datetime, timedelta
from pathlib import Path
import base64
import csv
import json

import pytest

from scripts import tcg_live_daily as daily
from scripts.latest_completed_meta import PUBLIC_RANKING_COLUMNS, validate_bundle
from storage import tcg_private_current as current
from storage.tcg_private_set_layout import latest_completed, FILES

REPO = Path(__file__).resolve().parents[1]
START = datetime(2026, 11, 26, 13, tzinfo=UTC)
PNG = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVQIHWP4z8DwHwAFgAI/ScL/nwAAAABJRU5ErkJggg==")


def window(end="2026-11-26T13:00:00Z", code="DLR", start="2026-11-05T17:00:00Z"):
    return {"code":code, "name":"Delta Reign Live window" if code=="DLR" else "New set",
            "start":start, "end":end,
            "catalog_version":"tcgl-expansion-boundaries-2026-11-07-issue36-c4-post-dlr-branch-v1"}


def bundle(path, win, rid):
    path.mkdir()
    with (path / "ranking.csv").open("w", encoding="utf-8", newline="") as out:
        writer=csv.writer(out)
        writer.writerow(PUBLIC_RANKING_COLUMNS)
        writer.writerow([1,"Deck",70,70,70,70,70,9,2,2,100])
    (path / "heatmap.png").write_bytes(PNG)
    (path / "fragment.md").write_text("Private CURRENT", encoding="utf-8")
    manifest = {"schema_version":1,"artifact":"tcg-private-current",
        "game":"PTCG","format":"standard",
        "set":{k:win[k] for k in ("code","name")},
        "snapshot":{"collection_window":{k:win[k] for k in ("start","end")}},
        "source":{"acquisition":"Tournament API","contains_personal_data":False,
            "tournament_api":{"catalog_version":win["catalog_version"],"run_id":rid}},
        "inputs":{"acquisition_manifest":{"run_id":rid,"sha256":"a"*64}},
        "configuration":{"profile_sha256":"b"*64,"source_revision":"fixture-revision"},
        "outputs":{"ranking":{"sha256":current.sha(path/"ranking.csv"),"rows":1},
                   "heatmap":{"sha256":current.sha(path/"heatmap.png")}}}
    (path / "manifest.json").write_text(json.dumps(manifest),encoding="utf-8")
    return path


def receipt(rid):
    return {"raw_manifest_sha256":"a"*64,"effective_yaml_sha256":"b"*64,
            "backup_sha256":"c"*64,"replay_manifest_sha256":"d"*64,
            "source_revision":"fixture-revision","replay_network_calls":0,
            "replay_run_id":"replay-"+rid,"mars_rows":1}


def publish(tmp_path, win, rid, **kwargs):
    return current.publish_current(root=tmp_path/"ranking",
        bundle_dir=bundle(tmp_path/rid,win,rid),window=win,run_id=rid,
        evidence=kwargs.pop("evidence",receipt(rid)),**kwargs)


def test_same_ranking_new_raw_advances_pointer_and_keeps_history(tmp_path):
    a, ma = publish(tmp_path, window(), "run-one")
    b, mb = publish(tmp_path, window(end="2026-11-27T13:00:00Z"), "run-two")
    assert a != b and a.exists()
    assert ma["outputs"]["ranking"]["sha256"] == mb["outputs"]["ranking"]["sha256"]
    assert current.latest_current(tmp_path/"ranking")[0] == b
    assert latest_completed(tmp_path/"ranking") is None


def test_failure_before_pointer_preserves_previous(tmp_path):
    a, ma = publish(tmp_path, window(), "run-one")
    def crash(_):
        raise RuntimeError("before pointer")
    with pytest.raises(RuntimeError, match="before pointer"):
        publish(tmp_path, window(end="2026-11-27T13:00:00Z"), "run-two", failure_injector=crash)
    assert current.latest_current(tmp_path/"ranking") == (a,ma)
    b, _ = publish(tmp_path, window(end="2026-11-27T13:00:00Z"), "run-three")
    assert current.latest_current(tmp_path/"ranking")[0] == b


def test_corrupt_previous_rejected(tmp_path):
    a, _ = publish(tmp_path, window(), "run-one")
    (a / FILES["ranking"]).write_bytes(b"corruption")
    with pytest.raises(ValueError, match="hash mismatch"):
        current.latest_current(tmp_path/"ranking")


def test_current_never_accepted_by_completed_public_validator(tmp_path):
    win = window()
    src = bundle(tmp_path/"bundle",win,"run-one")
    with pytest.raises(ValueError, match="CURRENT bundle"):
        validate_bundle(src,{"action":"publish","completed_set":win})


def test_temp_cannot_publish(tmp_path):
    with pytest.raises(ValueError, match="TEMP"):
        publish(tmp_path, window(code="TMP-PTCGL-0123456789AB"), "run-temp")


def test_overlap_and_regression_rejected(tmp_path):
    publish(tmp_path, window(), "run-one")
    with pytest.raises(ValueError,match="regress"):
        publish(tmp_path,window(),"run-two")
    with pytest.raises(ValueError,match="overlaps"):
        publish(tmp_path,window(code="NEW",start="2026-11-25T17:00:00Z",end="2026-11-27T13:00:00Z"),"run-three")
    b, _ = publish(tmp_path,window(code="NEW",start="2026-11-28T17:00:00Z",end="2026-11-29T13:00:00Z"),"run-four")
    assert current.latest_current(tmp_path/"ranking")[0] == b


def test_completed_noop_does_not_suppress_current(tmp_path, monkeypatch):
    calls=[]
    def completed(**kwargs):
        calls.append(("completed", kwargs["private_raw_root"]))
        return {"action":"noop"}
    def run(**kwargs):
        calls.append(("current",kwargs["raw"]))
        return {"action":"published_current"}
    monkeypatch.setattr(daily,"run_job",completed)
    monkeypatch.setattr(daily,"run_current",run)
    monkeypatch.setattr(daily,"_catalog_for_current",lambda repo,job,catalog,*args:(catalog,False))
    for day in (0,1):
        report=daily.run_daily(repo_root=REPO,work_root=tmp_path/"work",sandbox_root=tmp_path/"sandbox",
            acquisition_started_at=START+timedelta(days=day))
        assert report["completed"]["action"]=="noop"
        assert report["current"]["action"]=="published_current"
    assert [name for name,_ in calls]==["current","completed","current","completed"]
    assert len({path for _,path in calls})==1


def test_observer_failure_retains_staged_ranking_and_never_publishes(tmp_path,monkeypatch):
    calls=[]
    def run(**kwargs):
        assert kwargs["defer_publication"]
        calls.append("stage")
        return {"action":"STAGED_KNOWN_OBSERVATION","run_id":"fixture",
                "evidence":{"replay_network_calls":0},"output":"staged"}
    def observer(*args):
        assert calls==["stage"]
        calls.append("observer")
        raise daily.ProvisionalGateError("relevant source authority failure")
    def forbidden(**kwargs):
        pytest.fail("unverified boundary cannot publish")
    monkeypatch.setattr(daily,"run_current",run)
    monkeypatch.setattr(daily,"_catalog_for_current",observer)
    monkeypatch.setattr(daily,"run_job",forbidden)
    monkeypatch.setattr(daily,"_publish_staged",forbidden)
    report=daily.run_daily(repo_root=REPO,work_root=tmp_path/"work",sandbox_root=tmp_path/"sandbox",
        acquisition_started_at=START)
    assert report["observer"]["status"]=="HOLD"
    assert report["current"]["staged"]["output"]=="staged"
    assert report["completed"]["action"]=="HOLD_OBSERVER"
    job=next((tmp_path/"work").iterdir())
    assert json.loads((job/"known-stage.json").read_text())["action"]=="STAGED_KNOWN_OBSERVATION"
    assert json.loads((job/"daily-report.json").read_text())==report
    assert calls==["stage","observer"]


def test_transition_requires_previous_current_to_be_immediately_completed(tmp_path):
    source=json.loads((REPO/"data/reference/ptcg_live_windows.json").read_text(encoding="utf-8"))
    boundary="2026-12-03T17:00:00Z"
    source["releases"][-1].update(next_release_datetime=boundary,is_current=False)
    entry=dict(source["releases"][-1])
    entry.update(code="NEW",name="New set",release_datetime=boundary,next_release_datetime=None,is_current=True)
    source["releases"].append(entry)
    cat=tmp_path/"catalog.json"
    cat.write_text(json.dumps(source),encoding="utf-8")
    _, prior=publish(tmp_path,window(),"run-one")
    after=datetime(2026,12,4,tzinfo=UTC)
    daily._validate_transition((None,prior),cat,after)
    prior["window"]["code"]="30C"
    with pytest.raises(ValueError,match="missed or incompatible"):
        daily._validate_transition((None,prior),cat,after)


def test_unknown_observer_evidence_stops_before_acquisition(tmp_path,monkeypatch):
    path=tmp_path/"review.json"
    path.write_text("{}",encoding="utf-8")
    monkeypatch.setattr(daily,"_matching_candidates",lambda *a:[
        {"expansion":"Unknown","state":"OFFICIAL_CONFLICT"}])
    with pytest.raises(daily.ProvisionalGateError):
        daily._catalog_for_current(REPO,tmp_path,REPO/"data/reference/ptcg_live_windows.json",START,path,None)


def test_current_acquisition_passes_explicit_tcg_scope(tmp_path, monkeypatch):
    class CheckedScope(Exception):
        pass
    def acquire(**kwargs):
        scope=kwargs["resolved_scope"]
        assert scope.game=="PTCG"
        assert scope.policy_id=="ptcg_tcgl_expansion_window_v1"
        assert scope.set_code=="DLR"
        assert scope.end_datetime==START
        assert kwargs["eligibility"].allowed_platforms==("PTCGL",)
        assert kwargs["min_request_interval_seconds"]==4.0
        assert kwargs["cache_ttl_min"]==0
        raise CheckedScope
    monkeypatch.setattr(daily,"run_limitless_api_acquisition",acquire)
    with pytest.raises(CheckedScope):
        daily.run_current(repo=REPO,job=tmp_path/"job",raw=tmp_path/"raw",
            backup=tmp_path/"backup",ranking=tmp_path/"ranking",
            catalog=REPO/"data/reference/ptcg_live_windows.json",started=START)


def test_invalid_replay_receipt_cannot_replace_current(tmp_path):
    a,_=publish(tmp_path,window(),"run-one")
    bad=receipt("run-two")
    bad["replay_network_calls"]=1
    with pytest.raises(ValueError,match="evidence mismatch"):
        publish(tmp_path,window(end="2026-11-27T13:00:00Z"),"run-two",evidence=bad)
    assert current.latest_current(tmp_path/"ranking")[0]==a


def test_binding_fetch_is_reference_only_and_bounded(tmp_path,monkeypatch):
    import requests
    class Response:
        status_code=200
        url=daily.SET_PAGE
        def __enter__(self): return self
        def __exit__(self,*args): pass
        def iter_content(self,chunk_size):
            assert chunk_size==65536
            yield b'<a href="/cards/30C">30th Celebration</a>'
    def get(url,**kwargs):
        assert url==daily.SET_PAGE
        assert kwargs["allow_redirects"] is False
        assert kwargs["stream"] is True
        assert kwargs["timeout"]==20
        return Response()
    monkeypatch.setattr(requests,"get",get)
    path=daily._fetch_binding_reference(tmp_path)
    receipt=json.loads((tmp_path/"identity-reference-receipt.json").read_text())
    assert receipt["sha256"]==current.sha(path)
    assert daily.exact_catalog_match(path.read_text(),"30th Celebration")[0]=="30C"
