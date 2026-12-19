/* A read-only copy of successfully transmitted RTP packets from these
 * two specifically launched QORKMODEM processes. Only loopback IPv4
 * UDP, only G.711 RTP. No BPF, promiscuous mode, or system-wide capture.
 * The monitor socket is nonblocking and packets may be dropped. */
#include "rtp_audio.h"
#include <sys/socket.h>
#include <sys/uio.h>
#include <netinet/in.h>
#include <arpa/inet.h>
#include <fcntl.h>
#include <unistd.h>
#include <stdlib.h>
#include <stdatomic.h>
#include <errno.h>
#include <string.h>
#define INTERPOSE(replacement, original) \
    __attribute__((used,section("__DATA,__interpose"))) \
    static const struct { const void *new_fn; const void *old_fn; } \
    interpose_##original = { (const void *)&replacement, (const void *)&original }
static _Atomic int tap_fd=-1;

__attribute__((constructor)) static void tap_init(void) {
    const char *value=getenv("QORKMODEM_AUDIO_FD");
    if(!value)return;
    char *end;
    long fd=strtol(value,&end,10);
    if(*end||fd<3||fd>65535)return;
    int type=0;socklen_t len=sizeof(type);
    struct sockaddr_storage peer;socklen_t plen=sizeof(peer);
    if(getsockopt((int)fd,SOL_SOCKET,SO_TYPE,&type,&len)<0 ||
       type!=SOCK_DGRAM || getpeername((int)fd,(struct sockaddr*)&peer,&plen)<0 ||
       peer.ss_family!=AF_UNIX)return;
    int fl=fcntl((int)fd,F_GETFL);
    if(fl<0||fcntl((int)fd,F_SETFL,fl|O_NONBLOCK)<0)return;
#ifdef SO_NOSIGPIPE
    int yes=1;
    if(setsockopt((int)fd,SOL_SOCKET,SO_NOSIGPIPE,&yes,sizeof(yes))<0)return;
#endif
    fcntl((int)fd,F_SETFD,FD_CLOEXEC);
    atomic_store(&tap_fd,(int)fd);
    const char marker[]="QORK_AUDIO_TAP: active\n";
    (void)write(2,marker,sizeof(marker)-1);
}

static bool local_udp(int fd,const struct sockaddr *sa,socklen_t salen) {
    struct sockaddr_storage peer;
    if(!sa){
        salen=sizeof(peer);
        if(getpeername(fd,(struct sockaddr*)&peer,&salen)<0)return false;
        sa=(struct sockaddr*)&peer;
    }
    if(salen<sizeof(struct sockaddr_in)||sa->sa_family!=AF_INET)return false;
    const struct sockaddr_in *ip=(const struct sockaddr_in*)sa;
    if((ntohl(ip->sin_addr.s_addr)>>24)!=127)return false;
    int type;socklen_t n=sizeof(type);
    return getsockopt(fd,SOL_SOCKET,SO_TYPE,&type,&n)==0&&type==SOCK_DGRAM;
}

static void copy_packet(int fd,const void *p,size_t n,const struct sockaddr *sa,socklen_t salen) {
    int dest=atomic_load(&tap_fd);
    size_t off,count;
    if(dest<0||fd==dest||n>2048||!qork_rtp(p,n,&off,&count)||!local_udp(fd,sa,salen))return;
    /* Do not retry or wait. Once the monitor closes, disable duplication. */
    if(send(dest,p,n,MSG_DONTWAIT)<0&&errno!=EAGAIN&&errno!=EWOULDBLOCK&&errno!=ENOBUFS&&errno!=EINTR)
        atomic_store(&tap_fd,-1);
}
static ssize_t tapped_sendto(int fd,const void *p,size_t n,int flags,const struct sockaddr *sa,socklen_t salen) {
    ssize_t rc=sendto(fd,p,n,flags,sa,salen);
    int saved=errno;
    if(rc>0&&(size_t)rc==n)copy_packet(fd,p,n,sa,salen);
    errno=saved;return rc;
}
static ssize_t tapped_send(int fd,const void *p,size_t n,int flags) {
    ssize_t rc=send(fd,p,n,flags);
    int saved=errno;
    if(rc>0&&(size_t)rc==n)copy_packet(fd,p,n,NULL,0);
    errno=saved;return rc;
}
static ssize_t tapped_sendmsg(int fd,const struct msghdr *msg,int flags) {
    ssize_t rc=sendmsg(fd,msg,flags);
    int saved=errno;
    if(atomic_load(&tap_fd)>=0&&rc>=12&&rc<=2048&&msg&&(size_t)msg->msg_iovlen<=1024){
        uint8_t data[2048];size_t pos=0;
        for(size_t i=0;i<(size_t)msg->msg_iovlen;i++) {
            size_t len=msg->msg_iov[i].iov_len;
            if(len>sizeof(data)-pos){pos=0;break;}
            memcpy(data+pos,msg->msg_iov[i].iov_base,len);pos+=len;
        }
        if(pos==(size_t)rc)copy_packet(fd,data,pos,msg->msg_name,msg->msg_namelen);
    }
    errno=saved;return rc;
}
INTERPOSE(tapped_sendto,sendto);
INTERPOSE(tapped_send,send);
INTERPOSE(tapped_sendmsg,sendmsg);
