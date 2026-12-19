"""Verify byte-for-byte local audio duplication and G.711 decode.
No real modem, sound device or external network is needed.
"""
import os
from pathlib import Path
import subprocess
import tempfile
from textwrap import dedent

root=Path(__file__).resolve().parent
with tempfile.TemporaryDirectory() as d:
    p=Path(d)
    source=(root/"audio_tap.c").read_text()
    # The Mach-O dyld registration is not supported by ELF/Linux.
    # Test the actual wrapper functions, with no dyld registration.
    source="\n".join(line for line in source.splitlines() if not line.startswith("INTERPOSE("))
    source+=dedent("""
    #include <assert.h>
    #include <stdio.h>
    int main(void) {
        uint8_t data[172]={0x80,0,0,1,0,0,0,0,0,0,0,1};
        for(int i=12;i<172;i++)data[i]=(uint8_t)i;
        size_t off,count;
        assert(qork_rtp(data,sizeof(data),&off,&count)&&off==12&&count==160);
        assert(qork_mulaw(0xff)==0&&qork_mulaw(0)==-32124);
        assert(qork_alaw(0xd5)==8&&qork_alaw(0x55)==-8);
        assert(!qork_rtp(data,12,&off,&count));
        data[1]=101;assert(!qork_rtp(data,sizeof(data),&off,&count));data[1]=0;
        int mon[2];assert(socketpair(AF_UNIX,SOCK_DGRAM,0,mon)==0);
        atomic_store(&tap_fd,mon[0]);
        int recv_sock=socket(AF_INET,SOCK_DGRAM,0),send_sock=socket(AF_INET,SOCK_DGRAM,0);
        assert(recv_sock>=0&&send_sock>=0);
        struct sockaddr_in addr={0};
        addr.sin_family=AF_INET;addr.sin_addr.s_addr=htonl(INADDR_LOOPBACK);
        assert(bind(recv_sock,(struct sockaddr*)&addr,sizeof(addr))==0);
        socklen_t alen=sizeof(addr);
        assert(getsockname(recv_sock,(struct sockaddr*)&addr,&alen)==0);
        uint8_t buf[2048];
        assert(tapped_sendto(send_sock,data,sizeof(data),0,(struct sockaddr*)&addr,alen)==sizeof(data));
        assert(recv(recv_sock,buf,sizeof(buf),0)==sizeof(data)&&memcmp(buf,data,sizeof(data))==0);
        assert(recv(mon[1],buf,sizeof(buf),0)==sizeof(data)&&memcmp(buf,data,sizeof(data))==0);
        /* Non-RTP data must reach its intended destination untouched but
           must not be duplicated to the sound monitor. */
        char msg[]="not RTP";
        assert(tapped_sendto(send_sock,msg,sizeof(msg),0,(struct sockaddr*)&addr,alen)==sizeof(msg));
        assert(recv(recv_sock,buf,sizeof(buf),0)==sizeof(msg));
        assert(recv(mon[1],buf,sizeof(buf),MSG_DONTWAIT)<0);
        close(mon[1]);
        assert(tapped_sendto(send_sock,data,sizeof(data),0,(struct sockaddr*)&addr,alen)==sizeof(data));
        assert(recv(recv_sock,buf,sizeof(buf),0)==sizeof(data));
        close(mon[0]);close(recv_sock);close(send_sock);
        puts("PASS: G.711 parser and known PCM values; exact RTP copy; non-RTP excluded; closed monitor does not interrupt UDP.");
        return 0;
    }
    """)
    (p/"tap_test.c").write_text(source)
    subprocess.run(["cc","-std=c11","-I",str(root),str(p/"tap_test.c"),"-o",str(p/"tap_test")],check=True)
    subprocess.run([str(p/"tap_test")],check=True,timeout=5)
