"""Read-only SystemConfiguration interface inventory. No preferences writes."""
import ctypes as C
import sys

def inventory():
    if sys.platform!="darwin":
        raise RuntimeError("Native interface inventory requires macOS")
    cf=C.CDLL("/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation")
    sc=C.CDLL("/System/Library/Frameworks/SystemConfiguration.framework/SystemConfiguration")
    def symbol(lib,name,restype,*args):
        f=getattr(lib,name)
        f.argtypes=list(args)
        f.restype=restype
        return f
    ptr=C.c_void_p
    copy=symbol(sc,"SCNetworkInterfaceCopyAll",ptr)
    bsd=symbol(sc,"SCNetworkInterfaceGetBSDName",ptr,ptr)
    typ=symbol(sc,"SCNetworkInterfaceGetInterfaceType",ptr,ptr)
    count=symbol(cf,"CFArrayGetCount",C.c_long,ptr)
    at=symbol(cf,"CFArrayGetValueAtIndex",ptr,ptr,C.c_long)
    getstring=symbol(cf,"CFStringGetCString",C.c_ubyte,ptr,ptr,C.c_long,C.c_uint32)
    release=symbol(cf,"CFRelease",None,ptr)
    def string(value):
        if not value:return None
        buf=C.create_string_buffer(256)
        return buf.value.decode("utf-8","replace") if getstring(value,buf,len(buf),0x08000100) else None
    arr=copy()
    if not arr:raise RuntimeError("SCNetworkInterfaceCopyAll returned no list")
    try:
        n=count(arr)
        if not 0<=n<=4096:raise RuntimeError("Unexpected native interface count")
        return [{"bsd":string(bsd(i)),"type":string(typ(i))} for k in range(n) for i in [at(arr,k)] if i]
    finally:release(arr)
