"""Simulated route lifecycle; NEVER invokes actual route or sudo."""
from unittest.mock import patch
from types import SimpleNamespace
import tempfile
from pathlib import Path
import json,os,time
import web_route as w

orig={"interface":"en0","gateway":"192.168.1.1","flags":"<UP,GATEWAY>"}
scope={**orig,"flags":"<UP,GATEWAY,IFSCOPE>"}
primary={"interface":"ppp0","gateway":"192.0.2.1","flags":"<UP,GATEWAY>"}

def test(has_scope,fail_change=False,proof=True):
    state={"default":dict(orig),"scope":dict(scope) if has_scope else None}
    calls=[]
    def route_info(name=None):
        data=state["scope"] if name=="en0" else state["default"]
        if data is None: raise RuntimeError("no route")
        return dict(data)
    def command(*args,**kw):
        calls.append(args)
        if args[0]=="add" and "-ifscope" in args:state["scope"]=dict(scope)
        elif args[0]=="change" and args[-1]=="192.0.2.1":
            if not fail_change:state["default"]=dict(primary)
        elif args[0]=="change" and args[-1]=="192.168.1.1":state["default"]=dict(orig)
        elif args[0]=="delete" and "-ifscope" in args:state["scope"]=None
        else:raise AssertionError(args)
        return SimpleNamespace(returncode=0)
    with tempfile.TemporaryDirectory() as d:
        p=Path(d)/"gateway-status.json"
        p.write_text(json.dumps({"online":True,"parent_pid":os.getpid(),"gateway_pid":os.getpid(),
                             "sent":1 if proof else 0,"received":1,"upstream":"en0","router":"192.168.1.1"}))
        (p.parent/"web-test-proof.json").write_text(json.dumps({"parent_pid":os.getpid(),"gateway_pid":os.getpid(),"time":time.time(),"interface":"ppp0"}))
        with patch.object(w.sys,"platform","darwin"),patch.object(w.sys,"argv",["web_route",str(p)]), \
             patch.object(w.os,"geteuid",lambda:501),patch.object(w,"route_info",route_info), \
             patch.object(w,"current_ppp",lambda:"ppp0"),patch.object(w,"proxy_active",lambda:False), \
             patch.object(w,"command",command),patch.object(w,"TRIAL_SECONDS",0), \
             patch("builtins.input",return_value="YES"),patch.object(w.subprocess,"run",return_value=SimpleNamespace(returncode=0)):
            try:
                w.main()
            except RuntimeError:
                assert fail_change or not proof
    assert state["default"]==orig
    assert (state["scope"] is not None)==has_scope
    if proof and not fail_change:assert ("change","default","192.168.1.1") in calls
    if not proof:assert not calls
test(True)
test(False)
test(False,fail_change=True)
test(False,proof=False)
print("PASS: mocked primary route install/restore, owned-scope cleanup, failed-route rollback, requires prior packet proof.")
