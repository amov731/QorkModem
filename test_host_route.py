"""Mock-only route proof, never modifies network or invokes sudo."""
import json, tempfile
from pathlib import Path
from unittest.mock import patch,MagicMock
from types import SimpleNamespace
import internet_test as t

IP="93.184.216.34"
PEER="192.0.2.1"
DEFAULT={"interface":"en0","gateway":"192.168.1.1","destination":"default","flags":"<UP,GATEWAY,STATIC>"}
HOST={"interface":"ppp0","gateway":PEER,"destination":IP,"flags":"<UP,GATEWAY,HOST,STATIC>"}

def exercise(mode):
    state={"host":None,"calls":[]}
    def route(addr):
        if addr=="default":return DEFAULT.copy()
        return (state["host"] or DEFAULT).copy()
    def command(args,**kw):
        state["calls"].append(args)
        if "add" in args:
            assert "-ifscope" not in args and args[-2:]==[IP,PEER]
            if mode=="conflict":
                raise t.subprocess.CalledProcessError(1,args)
            state["host"]=HOST.copy()
        elif "delete" in args:
            assert state["host"]==HOST
            assert args[-2:]==[IP,PEER]
            state["host"]=None
        return SimpleNamespace(returncode=0)
    sock=MagicMock()
    sock.__enter__.return_value=sock
    sock.recv.side_effect=[b"HTTP/1.1 200 OK\r\n\r\nQORK",b""]
    if mode=="timeout":sock.connect.side_effect=TimeoutError("simulated failed TCP")
    if mode=="changed":
        def moved(_):
            state["host"]={**HOST,"interface":"en1","gateway":"192.168.1.254"}
            raise TimeoutError("route changed during connection")
        sock.connect.side_effect=moved
    with tempfile.TemporaryDirectory() as d:
        status=Path(d)/"gateway-status.json"
        status.write_text(json.dumps({"online":True,"sent":1,"received":1,"parent_pid":123,"gateway_pid":124}))
        with patch.object(t.sys,"platform","darwin"),patch.object(t.sys,"argv",["internet_test.py",IP,str(status),"--authorized"]), \
             patch.object(t.socket,"getaddrinfo",return_value=[(None,None,None,None,(IP,80))]), \
             patch.object(t,"current_ppp",return_value="ppp0"),patch.object(t,"counters"), \
             patch.object(t,"get_route",side_effect=route),patch.object(t.subprocess,"run",side_effect=command), \
             patch.object(t.socket,"socket",return_value=sock):
            try:t.main()
            except (TimeoutError,t.subprocess.CalledProcessError):
                assert mode!="success"
            else:assert mode=="success"
        assert (status.parent/"web-test-proof.json").exists()==(mode=="success")
        deletes=[x for x in state["calls"] if "delete" in x]
        assert bool(deletes)==(mode in ("success","timeout"))
        sock.setsockopt.assert_not_called()
        if mode!="conflict":sock.bind.assert_called_once_with(("192.0.2.2",0))
        assert route("default")==DEFAULT
        if mode in ("success","timeout"):assert state["host"] is None
        if mode=="changed":assert state["host"]["interface"]=="en1"
for mode in ("success","timeout","conflict","changed"):exercise(mode)
print("PASS: exact unscoped proof route, explicit PPP source, unchanged default, proof gate, timeout rollback and foreign-route preservation.")
