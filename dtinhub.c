/* dTinHub: native Mac PPP IPv4 web gateway using private libslirp.
 * Public IPv4 TCP, UDP and ICMP echo.
 * No IPv6, DHCP, private-address web access, host forwarding
 * or emulation. The helper runs as the normal user, pinned to the existing
 * direct upstream physical interface.
 */
#include <libslirp.h>
#include <arpa/inet.h>
#include <errno.h>
#include <ifaddrs.h>
#include <inttypes.h>
#include <net/if.h>
#include <netinet/in.h>
#include <poll.h>
#include <signal.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/socket.h>
#include <time.h>
#include <unistd.h>

#ifndef IP_BOUND_IF
#ifdef __APPLE__
#define IP_BOUND_IF 25
#endif
#endif

enum { MTU=1500 };
static const uint8_t host_mac[6]={0x52,0x55,192,0,2,1};
static const uint8_t guest_mac[6]={0x02,0x51,0x4f,0x52,0x4b,0x02};
static const uint8_t guest_ip[4]={192,0,2,2}, host_ip[4]={192,0,2,1};
struct timer_entry {
    SlirpTimerCb cb;
    void *arg;
    int64_t deadline;
    struct timer_entry *next;
};
struct gateway {
    int link;
    unsigned int ifindex;
    struct timer_entry *timers;
    bool arp_reply;
    uint8_t arp_mac[6];
    uint64_t input_count, input_rejected, output_count, output_rejected,
             output_sent, output_dropped, arp_requests;
};
struct polls { struct pollfd *fds; int count, capacity; };

static volatile sig_atomic_t stopping=0;
static void stop_signal(int signal_number) {(void)signal_number;stopping=1;}
static void counters(const struct gateway *g,const char *label) {
    fprintf(stderr,"dTinHub %s: admitted=%" PRIu64 " rejected=%" PRIu64
        " slirp_ipv4=%" PRIu64 " reply_rejected=%" PRIu64 " reply_sent=%" PRIu64
        " reply_dropped=%" PRIu64 " arp_requests=%" PRIu64 "\n",
        label,g->input_count,g->input_rejected,g->output_count,g->output_rejected,
        g->output_sent,g->output_dropped,g->arp_requests);
}
static bool milestone(uint64_t n) {return n && !(n&(n-1));}
static void fail(const char *s) { perror(s); exit(2); }
static int64_t monotonic_ns(void *ignored) {
    (void)ignored;
    struct timespec now;
    if (clock_gettime(CLOCK_MONOTONIC,&now)<0) fail("clock");
    return (int64_t)now.tv_sec*1000000000LL+now.tv_nsec;
}
static uint16_t be16(const uint8_t *p) { return (uint16_t)((p[0]<<8)|p[1]); }
static bool public_v4(const uint8_t *a) {
    if(a[0]==0||a[0]==10||a[0]==127||a[0]>=224) return false;
    if(a[0]==100&&(a[1]&192)==64) return false;
    if(a[0]==169&&a[1]==254) return false;
    if(a[0]==172&&(a[1]&240)==16) return false;
    if(a[0]==192&&(a[1]==168||(a[1]==0&&(a[2]==0||a[2]==2))||(a[1]==88&&a[2]==99))) return false;
    if(a[0]==198&&(a[1]==18||a[1]==19||(a[1]==51&&a[2]==100))) return false;
    if(a[0]==203&&a[1]==0&&a[2]==113) return false;
    return true;
}
static bool packet_allowed(const uint8_t *p,size_t n,bool outgoing) {
    if(n<28||n>MTU||p[0]!=0x45||be16(p+2)!=n) return false;
    if((p[6]&0xbf)||p[7]) return false;
    const uint8_t *external=p+(outgoing?16:12);
    const uint8_t *local=p+(outgoing?12:16);
    if(memcmp(local,guest_ip,4)||!public_v4(external))return false;
    if(p[9]==1){
        if(p[20]==(outgoing?8:0) && p[21]==0)return true;
        return !outgoing && n>=56 && (p[20]==3 || p[20]==11 || p[20]==12);
    }
    if(p[9]==6){
        if(n<40)return false;
        unsigned h=(p[32]>>4)*4U;
        if(h<20||20+h>n)return false;
        if((p[33]&0x20)||be16(p+38))return false;
        return true;
    }
    if(p[9]==17){
        return be16(p+24)==n-20;
    }
    return false;
}
static void ethernet(uint8_t *frame,const uint8_t *dst,const uint8_t *src,uint16_t proto) {
    memcpy(frame,dst,6);memcpy(frame+6,src,6);
    frame[12]=(uint8_t)(proto>>8);frame[13]=(uint8_t)proto;
}
static void arp_packet(Slirp *s,const uint8_t *dst,const uint8_t *target,uint16_t op) {
    uint8_t f[42]={0};
    ethernet(f,dst,guest_mac,0x0806);
    uint8_t *a=f+14;
    a[1]=1;a[2]=8;a[4]=6;a[5]=4;
    a[6]=(uint8_t)(op>>8);a[7]=(uint8_t)op;
    memcpy(a+8,guest_mac,6);memcpy(a+14,guest_ip,4);
    memcpy(a+18,target,6);memcpy(a+24,host_ip,4);
    slirp_input(s,f,sizeof(f));
}
static ssize_t send_packet(const void *buf,size_t n,void *opaque) {
    struct gateway *g=opaque;
    const uint8_t *p=buf;
    if(n<14)return (ssize_t)n;
    uint16_t proto=be16(p+12);
    if(proto==0x0806 && n>=42 && be16(p+20)==1 && !memcmp(p+38,guest_ip,4)){
        /* Defer to avoid a reentrant slirp_input() from this callback. */
        memcpy(g->arp_mac,p+22,6);g->arp_reply=true;g->arp_requests++;
    }
    if(proto==0x0800 && n>=34){
        g->output_count++;
        size_t ipn=be16(p+16);
        if(ipn<=n-14 && packet_allowed(p+14,ipn,false)){
            ssize_t rc=send(g->link,p+14,ipn,MSG_DONTWAIT);
            if(rc<0 && errno!=EAGAIN && errno!=EWOULDBLOCK && errno!=ENOBUFS && errno!=EINTR)
                fail("PPP reply channel");
            /* A full local queue drops a packet; TCP retries it. */
            if (rc==(ssize_t)ipn)g->output_sent++;
            else g->output_dropped++;
        }else g->output_rejected++;
        if(milestone(g->output_count))counters(g,"reply");
    }
    return (ssize_t)n;
}
static void guest_error(const char *s,void *opaque){(void)opaque;fprintf(stderr,"slirp: %s\n",s);}
static void* new_timer(SlirpTimerCb cb,void *arg,void *opaque) {
    struct gateway *g=opaque;
    struct timer_entry *t=calloc(1,sizeof(*t));
    if(!t)fail("timer");
    t->cb=cb;t->arg=arg;t->deadline=-1;t->next=g->timers;g->timers=t;
    return t;
}
static void free_timer(void *timer,void *opaque) {
    struct gateway *g=opaque;
    struct timer_entry **t=&g->timers;
    while(*t && *t!=timer)t=&(*t)->next;
    if(*t){struct timer_entry *old=*t;*t=old->next;free(old);}
}
static void mod_timer(void *timer,int64_t expire,void *opaque) {
    (void)opaque;
    ((struct timer_entry *)timer)->deadline=expire;
}
static void register_fd(int fd,void *opaque) {
    struct gateway *g=opaque;
#ifdef __APPLE__
    /* Called when libslirp creates its IPv4 upstream sockets. Refuse to
       continue if the macOS interface binding fails. */
    if(setsockopt(fd,IPPROTO_IP,IP_BOUND_IF,&g->ifindex,sizeof(g->ifindex))<0)
        fail("Bind ISP socket to the existing upstream interface");
#else
    (void)fd;(void)g;
    fprintf(stderr,"This helper is intended for macOS.\n");exit(2);
#endif
}
static void unregister_fd(int fd,void *opaque){(void)fd;(void)opaque;}
static void notify(void *opaque){(void)opaque;}
static int add_poll(int fd,int events,void *opaque) {
    struct polls *p=opaque;
    if(p->count >= p->capacity){
        if(p->capacity >= 1048576){errno=EOVERFLOW;fail("poll capacity");}
        int capacity=p->capacity*2;
        struct pollfd *fds=realloc(p->fds,(size_t)capacity*sizeof(*fds));
        if(!fds)fail("grow poll table");
        p->fds=fds;
        p->capacity=capacity;
    }
    int i=p->count++;
    short e=0;
    if(events&SLIRP_POLL_IN)e|=POLLIN;
    if(events&SLIRP_POLL_OUT)e|=POLLOUT;
    if(events&SLIRP_POLL_PRI)e|=POLLPRI;
    p->fds[i]=(struct pollfd){.fd=fd,.events=e,.revents=0};
    return i;
}
static int revents(int i,void *opaque) {
    struct polls *p=opaque;
    if(i<0||i>=p->count)return SLIRP_POLL_ERR;
    short e=p->fds[i].revents;int r=0;
    if(e&POLLIN)r|=SLIRP_POLL_IN;
    if(e&POLLOUT)r|=SLIRP_POLL_OUT;
    if(e&POLLPRI)r|=SLIRP_POLL_PRI;
    if(e&(POLLERR|POLLNVAL))r|=SLIRP_POLL_ERR;
    if(e&POLLHUP)r|=SLIRP_POLL_HUP;
    return r;
}
static void fire_timers(struct gateway *g) {
    for(int count=0;count<64;count++){
        struct timer_entry *t=g->timers;
        int64_t now=monotonic_ns(NULL)/1000000;
        while(t && (t->deadline<0 || t->deadline>now))t=t->next;
        if(!t)return;
        t->deadline=-1;
        t->cb(t->arg); /* Callback may free this timer. */
    }
}
static void ipaddr(const char *s,struct in_addr *p){if(inet_pton(AF_INET,s,p)!=1){fprintf(stderr,"Bad IPv4 address\n");exit(2);}}
static struct sockaddr_in upstream_address(const char *name) {
    struct ifaddrs *list,*p;struct sockaddr_in out={0};
    if(getifaddrs(&list))fail("getifaddrs");
    for(p=list;p;p=p->ifa_next){
        if(p->ifa_addr&&p->ifa_addr->sa_family==AF_INET&&!strcmp(p->ifa_name,name)){
            out=*(struct sockaddr_in*)p->ifa_addr;out.sin_port=0;break;
        }
    }
    freeifaddrs(list);
    if(!out.sin_addr.s_addr){fprintf(stderr,"Upstream has no IPv4 address\n");exit(2);}
    return out;
}
int main(int argc,char **argv) {
    if(argc!=3){fprintf(stderr,"Usage: dtinhub inherited-fd upstream-if\n");return 2;}
    signal(SIGPIPE,SIG_IGN);
    struct sigaction action={0};
    action.sa_handler=stop_signal;
    sigemptyset(&action.sa_mask);
    if(sigaction(SIGTERM,&action,NULL)<0 || sigaction(SIGINT,&action,NULL)<0)
        fail("dTinHub shutdown handler");
    struct gateway g={0};g.link=atoi(argv[1]);g.ifindex=if_nametoindex(argv[2]);
    if(g.link<3||!g.ifindex||strncmp(argv[2],"en",2)){fprintf(stderr,"Invalid direct upstream\n");return 2;}
    if(strcmp(slirp_version_string(),"4.9.8")!=0){
        fprintf(stderr,"Expected private libslirp 4.9.8; got %s\n",slirp_version_string());return 2;
    }
    struct sockaddr_in upstream=upstream_address(argv[2]);
    SlirpConfig cfg={0};
    cfg.version=4;cfg.in_enabled=true;cfg.in6_enabled=false;
    cfg.restricted=0;cfg.disable_host_loopback=true;
    cfg.disable_dns=true;cfg.disable_dhcp=true;cfg.enable_emu=false;
    cfg.if_mtu=MTU;cfg.if_mru=MTU;
    cfg.outbound_addr=&upstream;
    ipaddr("192.0.2.0",&cfg.vnetwork);ipaddr("255.255.255.0",&cfg.vnetmask);
    ipaddr("192.0.2.1",&cfg.vhost);ipaddr("192.0.2.3",&cfg.vnameserver);
    ipaddr("192.0.2.15",&cfg.vdhcp_start);
    const SlirpCb callbacks={
        .send_packet=send_packet,.guest_error=guest_error,.clock_get_ns=monotonic_ns,
        .timer_new=new_timer,.timer_free=free_timer,.timer_mod=mod_timer,
        .register_poll_fd=register_fd,.unregister_poll_fd=unregister_fd,.notify=notify
    };
    Slirp *s=slirp_new(&cfg,&callbacks,&g);
    if(!s){fprintf(stderr,"slirp initialization failed\n");return 2;}
    const uint8_t broadcast[6]={255,255,255,255,255,255}, zero[6]={0};
    arp_packet(s,broadcast,zero,1);
    if(send(g.link,"READY",5,0)!=5)fail("gateway ready");
    fprintf(stderr,"dTinHub private libslirp 4.9.8 ready; public IPv4 TCP, UDP and ICMP echo enabled.\n");
    pid_t supervisor=getppid();
    struct polls p={.capacity=256};
    p.fds=calloc(p.capacity,sizeof(*p.fds));
    if(!p.fds)fail("poll table");
    while(!stopping && supervisor>1 && getppid()==supervisor){
        p.count=1;p.fds[0]=(struct pollfd){.fd=g.link,.events=POLLIN};
        uint32_t timeout=100;
        slirp_pollfds_fill(s,&timeout,add_poll,&p);
        if(timeout>100)timeout=100;
        int rc=poll(p.fds,p.count,(int)timeout);
        if(rc<0&&errno==EINTR)continue;
        if(rc<0)fail("poll");
        slirp_pollfds_poll(s,0,revents,&p);
        if(p.fds[0].revents&(POLLERR|POLLHUP|POLLNVAL))break;
        if(p.fds[0].revents&POLLIN){
            uint8_t f[14+MTU+1];
            ssize_t n=recv(g.link,f+14,MTU+1,0);
            if(n<0 && (errno==EINTR||errno==EAGAIN||errno==ENOBUFS))continue;
            if(n<0)fail("PPP receive channel");
            if(!n)continue;
            if(packet_allowed(f+14,(size_t)n,true)){
                g.input_count++;
                ethernet(f,host_mac,guest_mac,0x0800);
                slirp_input(s,f,(int)n+14);
                if(milestone(g.input_count))counters(&g,"input");
            }else{
                g.input_rejected++;
                if(milestone(g.input_rejected))counters(&g,"filter");
            }
        }
        if(g.arp_reply){g.arp_reply=false;arp_packet(s,g.arp_mac,g.arp_mac,2);}
        fire_timers(&g);
    }
    counters(&g,"final");
    free(p.fds);
    slirp_cleanup(s);
    return 0;
}
