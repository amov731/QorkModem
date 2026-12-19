from unittest.mock import patch
from types import SimpleNamespace
import restore_route as r

original=("en0","192.168.1.1")
ppp=("ppp0","192.0.2.1")
foreign=("utun2",None)

def refused(fn):
    try: fn()
    except RuntimeError: return
    raise AssertionError("expected refusal")

with patch.object(r.subprocess,"run") as run:
    run.return_value=SimpleNamespace(returncode=0,stdout="   gateway: 192.168.1.1\n interface: en0\n")
    assert r.read_default()==original
    run.return_value=SimpleNamespace(returncode=1,stderr="route: not in table")
    assert r.read_default() is None
    run.return_value=SimpleNamespace(returncode=1,stderr="permission denied")
    refused(r.read_default)
with patch.object(r.subprocess,"check_output",side_effect=["192.168.1.1\n","  interface: en1\n"]):
    refused(lambda:r.physical_router(*original))
with patch.object(r,"physical_router"),patch.object(r,"current_ppp",return_value="ppp0"), \
     patch.object(r.sys.stdin,"isatty",return_value=True), patch("builtins.input",return_value="yes"), \
     patch.object(r.time,"sleep"),patch.object(r.subprocess,"run") as run:
    for before,verb in ((None,"add"),(ppp,"change"),(("ppp0",None),"change")):
        with patch.object(r,"read_default",side_effect=[before,before,original]):
            r.verify(*original)
            assert run.call_args.args[0][-3:]==[verb,"default",original[1]]
    run.reset_mock()
    with patch.object(r,"read_default",return_value=original):
        r.verify(*original)
    for before in (foreign,("en1","192.168.1.10"),("ppp1",None),("ppp0","192.0.2.9")):
        with patch.object(r,"read_default",return_value=before):
            refused(lambda:r.verify(*original))
    run.assert_not_called()
    with patch.object(r,"read_default",side_effect=[ppp,foreign]):
        refused(lambda:r.verify(*original))
    assert run.call_count==1 and run.call_args.args[0][-1]=="-v"
    with patch.object(r,"read_default",return_value=ppp):
        refused(lambda:r.verify(*original))
print("PASS: route ownership, DHCP mismatch, authorization race, restoration and verification")
