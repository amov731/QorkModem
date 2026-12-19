/* Only standard G.711 RTP packets; all decoding is for playback, not
 * for any part of the underlying modem protocol. */
#ifndef QORK_RTP_AUDIO_H
#define QORK_RTP_AUDIO_H
#include <stddef.h>
#include <stdint.h>
#include <stdbool.h>

static inline bool qork_rtp(const uint8_t *p, size_t n, size_t *off, size_t *count) {
    if (n < 12 || (p[0] >> 6) != 2 || ((p[1]&127)!=0 && (p[1]&127)!=8))
        return false;
    size_t h=12+4*(p[0]&15);
    if(h>n) return false;
    if(p[0]&16) {
        if(n-h<4) return false;
        size_t ext=4+4*((size_t)p[h+2]*256+p[h+3]);
        if(ext>n-h) return false;
        h+=ext;
    }
    size_t len=n-h;
    if(p[0]&32) {
        if(!len||!p[n-1]||p[n-1]>len) return false;
        len-=p[n-1];
    }
    if(len<40||len>320) return false;
    *off=h;*count=len;
    return true;
}

static inline int16_t qork_mulaw(uint8_t v) {
    v=(uint8_t)~v;
    int t=((v&15)<<3)+132;
    t<<=(v&112)>>4;
    return (int16_t)((v&128)?132-t:t-132);
}

static inline int16_t qork_alaw(uint8_t v) {
    v^=0x55;
    int t=(v&15)<<4;
    int seg=(v&112)>>4;
    t+=seg?264:8;
    if(seg>1)t<<=seg-1;
    return (int16_t)((v&128)?t:-t);
}
#endif
