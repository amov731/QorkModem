"""Tests route ownership and managed trial sequence, with no real networking."""
import asyncio
from pathlib import Path
from unittest.mock import patch, AsyncMock
from types import SimpleNamespace
import tempfile
import native_trial as n

ORIG={"interface":"en0","gateway":"192.168.1.1","flags":"<UP,GATEWAY,STATIC>"}
SCOPE={**ORIG,"flags":"<UP,GATEWAY,IFSCOPE>"}
PPP={"interface":"ppp0","gateway":"192.0.2.1","flags":"<UP,GATEWAY>"}
FOREIGN={"interface":"en1","gateway":"192.168.5.1","flags":"<UP,GATEWAY>"}
DATA={"upstream":"en0","router":"192.168.1.1","online":True,"sent":2,"received":3}

async def route_lifecycle(existing,final,fail_add=False):
    state={"default":dict(ORIG),"scope":dict(SCOPE) if existing else None,"calls":[]}
    def route(scope=None):
        value=state["scope"] if scope else state["default"]
        return dict(value) if value else None
    def cmd(*args,**kw):
        state["calls"].append(args)
        if args[0]=="add" and "-ifscope" in args:
            if fail_add:raise RuntimeError("scoped add failed")
            state["scope"]=dict(SCOPE)
        elif args[0]=="delete" and "-ifscope" in args:
            state["scope"]=None
        elif args[0] in ("add","change") and args[-1]==ORIG["gateway"]:
            state["default"]=dict(ORIG)
        else:raise AssertionError(args)
        return SimpleNamespace(returncode=0)
    with patch.object(n,"route",route),patch.object(n,"route_command",cmd),patch.object(n,"proxy_active",return_value=False), \
         patch.object(n.subprocess,"run",return_value=SimpleNamespace(returncode=0)),patch.object(n.asyncio,"sleep",new=AsyncMock()):
        u=n.Uplink(DATA)
        try:
            u.prepare()
        except RuntimeError:
            assert fail_add
            await u.restore()
            assert state["default"]==ORIG
            return
        assert state["default"]==ORIG, "default changed before Apple PPP launch"
        u.touched=True
        u.ppp="ppp0"
        state["default"]=dict(final) if final else None
        await u.restore()
        if final==FOREIGN:
            assert state["default"]==FOREIGN
            assert state["scope"] is not None
        else:
            assert state["default"]==ORIG
            assert (state["scope"] is not None)==existing

async def managed_sequence(success):
    events=[]
    class FakeUplink:
        interface="en0";router=ORIG["gateway"]
        def __init__(self,_): self.ppp=None;self.touched=False
        def prepare(self):events.append("scope prepared")
        async def restore(self):events.append("uplink restored")
        def scoped_ok(self):return True
    class FakeChild:
        def __init__(self,args,log=None):
            assert args[0:3]==["/usr/bin/sudo","-n","/usr/sbin/pppd"]
            assert "defaultroute" in args and "nodefaultroute" not in args
            events.append("Apple PPP launched")
        def poll(self):return None
        async def stop(self):events.append("PPP stopped")
    async def wait_ppp(path,uplink,pppd):
        uplink.ppp="ppp0"
        return "ppp0"
    async def proof(*args):
        events.append("proof")
        if not success:raise RuntimeError("failed proof")
    async def no_watch(*args):await asyncio.Event().wait()
    with tempfile.TemporaryDirectory() as d:
        path=Path(d)/"gateway-status.json"
        with patch.object(n,"status",return_value=DATA),patch.object(n,"Uplink",FakeUplink), \
             patch.object(n,"Child",FakeChild),patch.object(n,"wait_ppp",wait_ppp),patch.object(n,"route",return_value=PPP), \
             patch.object(n,"watch_parent",no_watch),patch.object(n,"nwi"),patch.object(n,"prove_native",proof),patch.object(n,"TRIAL",0):
            try:await n.trial(path,"93.184.216.34","/dev/ttys003")
            except RuntimeError:assert not success
            else:assert success
    assert events==["scope prepared","Apple PPP launched","proof","PPP stopped","uplink restored"],events

async def main():
    await route_lifecycle(False,PPP)
    await route_lifecycle(True,PPP)
    await route_lifecycle(False,None)
    await route_lifecycle(False,FOREIGN)
    await route_lifecycle(False,ORIG,True)
    await managed_sequence(True)
    await managed_sequence(False)
    print("PASS: scope prepared before native pppd, proof after native route, stop PPP before restoration, existing/foreign route protection.")
asyncio.run(main())
