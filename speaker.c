/* Core Audio output only. Receives copies of this call's outgoing RTP
 * from its two modem processes on inherited, private socketpairs. */
#include "rtp_audio.h"
#include <AudioToolbox/AudioQueue.h>
#include <poll.h>
#include <pthread.h>
#include <signal.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>
#include <sys/socket.h>
#include <errno.h>

enum { FRAME=160,RING=1600,BUFFERS=3 };
struct channel {int16_t sample[RING];unsigned head,len;uint32_t ssrc;uint16_t seq;bool seen;};
struct speaker {pthread_mutex_t lock;struct channel ch[2];unsigned packets[2];};
static volatile sig_atomic_t stopping=0;
static void stop_signal(int sig){(void)sig;stopping=1;}

static void output(void *arg,AudioQueueRef queue,AudioQueueBufferRef buf) {
    struct speaker *s=arg;
    int16_t *out=buf->mAudioData;
    memset(out,0,FRAME*sizeof(*out));
    if(!pthread_mutex_trylock(&s->lock)){
        for(unsigned i=0;i<FRAME;i++) {
            int sum=0;
            for(unsigned c=0;c<2;c++){
                struct channel *ch=&s->ch[c];
                if(ch->len){
                    sum+=ch->sample[ch->head];
                    ch->head=(ch->head+1)%RING;ch->len--;
                }
            }
            /* Low monitor gain: peak at 1/4 of digital full-scale across
               both directions combined. Never writes into the modem. */
            out[i]=(int16_t)(sum/8);
        }
        pthread_mutex_unlock(&s->lock);
    }
    buf->mAudioDataByteSize=FRAME*sizeof(*out);
    if(!stopping)AudioQueueEnqueueBuffer(queue,buf,0,NULL);
}

static void add(struct speaker *s,int dir,const uint8_t *p,size_t n) {
    size_t off,count;
    if(!qork_rtp(p,n,&off,&count))return;
    uint16_t seq=(uint16_t)(p[2]*256+p[3]);
    uint32_t ssrc=((uint32_t)p[8]<<24)|((uint32_t)p[9]<<16)|((uint32_t)p[10]<<8)|p[11];
    struct channel *ch=&s->ch[dir];
    if(ch->seen&&ch->ssrc==ssrc&&ch->seq==seq)return;
    ch->seen=true;ch->ssrc=ssrc;ch->seq=seq;
    pthread_mutex_lock(&s->lock);
    for(size_t i=0;i<count;i++){
        if(ch->len==RING){ch->head=(ch->head+1)%RING;ch->len--;}
        uint8_t sample=p[off+i];
        ch->sample[(ch->head+ch->len)%RING]=(p[1]&127)==0?qork_mulaw(sample):qork_alaw(sample);
        ch->len++;
    }
    pthread_mutex_unlock(&s->lock);
    if(++s->packets[dir]==1){
        fprintf(stderr,"QORK_AUDIO: received actual RTP direction %d, codec %s\n",dir,(p[1]&127)?"A-law":"mu-law");fflush(stderr);
    }
}
int main(int argc,char **argv) {
    if(argc!=3){fprintf(stderr,"Usage: speaker fd1 fd2\n");return 2;}
    struct speaker s={.lock=PTHREAD_MUTEX_INITIALIZER};
    struct pollfd fd[2]={{.fd=atoi(argv[1]),.events=POLLIN},{.fd=atoi(argv[2]),.events=POLLIN}};
    if(fd[0].fd<3||fd[1].fd<3)return 2;
    signal(SIGTERM,stop_signal);signal(SIGINT,stop_signal);signal(SIGHUP,stop_signal);
    AudioStreamBasicDescription fmt={0};
    fmt.mSampleRate=8000;fmt.mFormatID=kAudioFormatLinearPCM;
    fmt.mFormatFlags=kAudioFormatFlagIsSignedInteger|kAudioFormatFlagIsPacked;
    fmt.mBytesPerPacket=2;fmt.mFramesPerPacket=1;fmt.mBytesPerFrame=2;
    fmt.mChannelsPerFrame=1;fmt.mBitsPerChannel=16;
    AudioQueueRef queue=NULL;
    OSStatus status=AudioQueueNewOutput(&fmt,output,&s,NULL,NULL,0,&queue);
    if(status){fprintf(stderr,"Core Audio setup failed: %d\n",(int)status);return 2;}
    for(int i=0;i<BUFFERS;i++){
        AudioQueueBufferRef buf;
        status=AudioQueueAllocateBuffer(queue,FRAME*2,&buf);
        if(status)goto end;
        output(&s,queue,buf);
    }
    status=AudioQueueStart(queue,NULL);
    if(status)goto end;
    fprintf(stderr,"QORK_AUDIO: ready\n");fflush(stderr);
    while(!stopping){
        int ready=poll(fd,2,100);
        if(ready<0&&errno==EINTR)continue;
        if(ready<0)break;
        for(int i=0;i<2;i++){
            if(fd[i].revents&POLLIN){
                uint8_t p[2048];
                ssize_t n=recv(fd[i].fd,p,sizeof(p),MSG_DONTWAIT);
                if(n>0)add(&s,i,p,(size_t)n);
            }
        }
    }
end:
    stopping=1;
    AudioQueueStop(queue,true);AudioQueueDispose(queue,true);
    fprintf(stderr,"QORK_AUDIO: stopped; packets %u / %u\n",s.packets[0],s.packets[1]);fflush(stderr);
    return status?2:0;
}
