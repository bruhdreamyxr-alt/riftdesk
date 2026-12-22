// Conservative whole-drawing duplicate classifier. No global averaging can hide a local high-contrast change.
#pragma once
#include <cstdint>
#include <cstdlib>
#include <cstring>
static inline bool cadence_repeat(const uint8_t* a,const uint8_t* b,int w,int h) {
    const size_t bytes=size_t(w)*h*3;
    if (std::memcmp(a,b,bytes)==0) return true;
    if (w<16 || h<16) return false;
    // Fast early rejection; this is only a rejection gate, never an acceptance test.
    int64_t subsum=0, samples=0;
    for(int y=0;y<h;y+=8) for(int x=0;x<w;x+=8) {
        size_t k=(size_t(y)*w+x)*3;
        subsum+=abs(int(a[k])-b[k])+abs(int(a[k+1])-b[k+1])+abs(int(a[k+2])-b[k+2]);samples+=3;
        if(samples>=4096 && subsum>samples*2) return false;
    }
    int64_t total=0, changed=0;
    for(int by=0;by<h;by+=16) for(int bx=0;bx<w;bx+=16) {
        int blocksum=0, strong=0, area=0;
        for(int y=by;y<h && y<by+16;y++) for(int x=bx;x<w && x<bx+16;x++) {
            size_t i=(size_t(y)*w+x)*3;int d0=abs(int(a[i])-b[i]),d1=abs(int(a[i+1])-b[i+1]),d2=abs(int(a[i+2])-b[i+2]);
            int m=d0>d1?d0:d1;m=m>d2?m:d2;
            blocksum+=d0+d1+d2;area++;strong+=m>8;
            // Even a single large local change is not disposable.
            if(m>24) return false;
        }
        // Reject local motion/edges even when the whole frame is nearly identical.
        if(strong>2 || blocksum>area*3*2) return false;
        total+=blocksum;changed+=strong;
    }
    return total*4<=int64_t(bytes)*3 && changed*1000<=int64_t(w)*h;
}
