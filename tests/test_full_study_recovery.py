"""Offline regressions for mode 22: no real SAIA requests."""
import argparse
import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pandas as pd
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))
import pool_manager as pm
import preflight
import run_full_study as driver
import confirm_positives as cp


def args_for(tmp_path, sample='99999'):
    corpus = tmp_path / 'corpus'
    corpus.mkdir(exist_ok=True)
    return argparse.Namespace(data_root=str(tmp_path), corpus=str(corpus),
        workroot=str(tmp_path / '.workingset'), sample=sample, test=False,
        cap=100000, narrow=50, gold=100, final=500, min_score=2.0,
        short_pages=6, max_short_frac=0.2, seed=42, pretest_n=None)


def test_large_target_keeps_canonical_sets(tmp_path, monkeypatch):
    a = args_for(tmp_path)
    monkeypatch.setattr(preflight, 'require_study_panel', lambda *_: ['a','b','c'])
    (tmp_path/'.workingset/final').mkdir(parents=True)
    (tmp_path/'.workingset/final/manifest.csv').write_text('id\np\n')
    calls=[]
    def run(cmd, **kwargs):
        calls.append(cmd)
        return SimpleNamespace(returncode=0)
    assert driver.run_study(a, run)==0
    assert calls[0][calls[0].index('--mode')+1]=='prepare-study'
    assert calls[0][calls[0].index('--final')+1]=='500'
    assert calls[0][calls[0].index('--cap')+1]=='100000'
    assert calls[1][calls[1].index('--target')+1]=='99999'
    a.sample='all'
    assert driver.run_study(a, run)==0
    assert '--all_candidates' in calls[-1] and '--target' not in calls[-1]


def test_refill_failure_never_starts_annotation(tmp_path, monkeypatch):
    a=args_for(tmp_path)
    monkeypatch.setattr(preflight, 'require_study_panel', lambda *_: ['a','b','c'])
    calls=[]
    def run(cmd, **kwargs):
        calls.append(cmd)
        return SimpleNamespace(returncode=7)
    assert driver.run_study(a,run)==7
    assert len(calls)==1


def test_estimator_cap_keeps_pool_nonempty(tmp_path, monkeypatch):
    a=args_for(tmp_path)
    calls=[]
    monkeypatch.setattr(pm.subprocess,'run',lambda cmd,**kw: (calls.append(cmd) or SimpleNamespace(returncode=0)))
    assert pm.run_estimator(a,99999)==0
    assert int(calls[0][calls[0].index('--cap')+1])>50+100+99999


def test_incomplete_panel_refused(tmp_path, monkeypatch):
    monkeypatch.delenv('LNI_LEGACY_STUDY_MODEL', raising=False)
    monkeypatch.delenv('LNI_ALLOW_SINGLE_MODEL', raising=False)
    out=tmp_path/'results/model_selection'; out.mkdir(parents=True)
    file=out/'model_selection.json'
    file.write_text(json.dumps({'winner':{'model':'a'},'panel':[{'model':'a'}]}))
    monkeypatch.setattr(preflight,'list_models',lambda *a,**kw:['a','b','c'])
    with pytest.raises(SystemExit,match='three distinct'):
        preflight.require_study_panel(tmp_path,token='fake')
    file.write_text(json.dumps({'winner':{'model':'a'},'panel':[{'model':m} for m in ['a','b','c']]}))
    assert preflight.require_study_panel(tmp_path,token='fake')==['a','b','c']
    monkeypatch.setattr(preflight,'list_models',lambda *a,**kw:['a','b'])
    with pytest.raises(SystemExit,match='live SAIA'):
        preflight.require_study_panel(tmp_path,token='fake')


def test_resume_only_successful_labels(tmp_path):
    ck=tmp_path/'checkpoint.csv'
    pd.DataFrame([{'id':'positive','label_research_software':1,'llm_error':''},
                  {'id':'negative','label_research_software':0,'llm_error':''},
                  {'id':'error','label_research_software':None,'llm_error':'500'},
                  {'id':'invalid','label_research_software':2,'llm_error':''},
                  {'id':'contradictory','label_research_software':1,'llm_error':'incomplete'}]).to_csv(ck,index=False)
    assert cp.load_done_labels(ck)=={'positive':1,'negative':0}


def test_confirm_all_resume_and_incomplete(tmp_path, monkeypatch):
    root=tmp_path/'.workingset'; ckdir=tmp_path/'results/checkpoints'
    root.mkdir(); ckdir.mkdir(parents=True)
    monkeypatch.setattr(cp,'CHECKPOINT_DIR',ckdir)
    monkeypatch.setattr(cp,'OpenAI',lambda **kw:object())
    monkeypatch.setattr(cp.preflight,'require',lambda *a:None)
    monkeypatch.setattr(cp.preflight,'check_saia',lambda *a:None)
    monkeypatch.setattr(cp.preflight,'check_model',lambda *a:None)
    monkeypatch.setattr(cp.preflight,'check_data_root',lambda:[])
    monkeypatch.setenv('SAIA_API_KEY','fake')
    for name,papers in [('final',['a']),('pool',['b','c'])]:
        d=root/name; d.mkdir(); rows=[]
        for p in papers:
            pdf=d/(p+'.pdf');pdf.write_bytes(b'fake test pdf')
            rows.append({'id':p,'volume':'vol','rel_path':p+'.pdf','dst':str(pdf),'pages':8})
        pd.DataFrame(rows).to_csv(d/'manifest.csv',index=False)
    monkeypatch.setattr(cp,'pdf_to_paper',lambda p,*a:{'id':p.stem,'extraction_failed':False})
    called=[]; fail={'b'}
    def classify(client,paper,*a,**kw):
        pid=paper['id'];called.append(pid)
        return {'llm_error':'500'} if pid in fail else {'label_research_software':int(pid!='c')}
    monkeypatch.setattr(cp,'classify_paper',classify)
    monkeypatch.setattr(sys,'argv',['confirm','--set','final','--workroot',str(root),'--model','gemma-4-31b-it','--all_candidates'])
    with pytest.raises(SystemExit) as exc: cp.main()
    assert exc.value.code==4
    assert called==['a','b','c']
    fail.clear();called.clear();cp.main()
    assert called==['b']
    ck=next(ckdir.glob('*_checkpoint.csv'))
    assert cp.load_done_labels(ck)=={'a':1,'b':1,'c':0}
    assert len(pd.read_csv(ck))==3
    assert len(pd.read_csv(root/'final_confirmed/manifest.csv'))==2


def test_partial_panel_not_counted_and_successful_seats_reused(tmp_path, monkeypatch):
    root=tmp_path/'.workingset'; ckdir=tmp_path/'results/checkpoints'
    d=root/'final'; d.mkdir(parents=True); ckdir.mkdir(parents=True)
    pdf=d/'a.pdf'; pdf.write_bytes(b'fake test pdf')
    pd.DataFrame([{'id':'a','volume':'vol','rel_path':'a.pdf','dst':str(pdf),'pages':8}]).to_csv(d/'manifest.csv',index=False)
    monkeypatch.setattr(cp,'CHECKPOINT_DIR',ckdir)
    monkeypatch.setattr(cp,'OpenAI',lambda **kw:object())
    monkeypatch.setattr(cp.preflight,'require',lambda *a:None)
    monkeypatch.setattr(cp.preflight,'check_saia',lambda *a:None)
    monkeypatch.setattr(cp.preflight,'check_model',lambda *a:None)
    monkeypatch.setattr(cp.preflight,'check_data_root',lambda:[])
    monkeypatch.setenv('SAIA_API_KEY','fake')
    monkeypatch.setattr(cp,'pdf_to_paper',lambda p,*a:{'id':p.stem,'extraction_failed':False})
    called=[]; fail={'b'}
    def classify(client,paper,model,*a,**kw):
        called.append(model)
        if model in fail: return {'llm_error':'500'}
        return {'label_research_software':1, **{f'{d}_category':'example' for d in cp.cat.DIMENSIONS}}
    monkeypatch.setattr(cp,'classify_paper',classify)
    monkeypatch.setattr(sys,'argv',['confirm','--set','final','--workroot',str(root),'--models','a,b,c','--all_candidates'])
    with pytest.raises(SystemExit) as exc: cp.main()
    assert exc.value.code==4
    assert called==['a','b','c']
    ck=next(ckdir.glob('*_checkpoint.csv'))
    assert cp.load_done_labels(ck)=={}
    fail.clear();called.clear();cp.main()
    assert called==['b']
    assert cp.load_done_labels(ck)=={'a':1}
    assert not (root/'final_confirmed').exists()
    assert len(list(root.glob('final_*_confirmed/manifest.csv')))==1


def test_target_exhaustion_exit_code(tmp_path, monkeypatch):
    root=tmp_path/'.workingset'; ckdir=tmp_path/'results/checkpoints'
    d=root/'final'; d.mkdir(parents=True); ckdir.mkdir(parents=True)
    pdf=d/'a.pdf';pdf.write_bytes(b'fake test pdf')
    pd.DataFrame([{'id':'a','volume':'vol','rel_path':'a.pdf','dst':str(pdf),'pages':8}]).to_csv(d/'manifest.csv',index=False)
    monkeypatch.setattr(cp,'CHECKPOINT_DIR',ckdir)
    monkeypatch.setattr(cp,'OpenAI',lambda **kw:object())
    monkeypatch.setattr(cp.preflight,'require',lambda *a:None)
    monkeypatch.setattr(cp.preflight,'check_saia',lambda *a:None)
    monkeypatch.setattr(cp.preflight,'check_model',lambda *a:None)
    monkeypatch.setattr(cp.preflight,'check_data_root',lambda:[])
    monkeypatch.setenv('SAIA_API_KEY','fake')
    monkeypatch.setattr(cp,'pdf_to_paper',lambda p,*a:{'id':p.stem,'extraction_failed':False})
    monkeypatch.setattr(cp,'classify_paper',lambda *a,**kw:{'label_research_software':1})
    monkeypatch.setattr(sys,'argv',['confirm','--set','final','--workroot',str(root),'--model','gemma-4-31b-it','--target','99999'])
    with pytest.raises(SystemExit) as exc: cp.main()
    assert exc.value.code==3
    assert len(pd.read_csv(root/'final_confirmed/manifest.csv'))==1
