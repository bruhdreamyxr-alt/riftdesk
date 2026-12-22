// Shared by the RIFE worker (quarter-step timing) and CPU repair (geometry).
// Sample signed local detail only where source RGB changed. A displacement
// gets votes from matching bright and dark lines, with mismatches subtracted.
#pragma once
#include <stdint.h>
#include <stdlib.h>

enum { NO_TRACK, TRACKED, RIGID };
// A static background and two matching, detailed foreground regions are needed.
typedef struct { int x,y,value; } InkEdge;
enum { INK_STEP=3, INK_MAX=5000, INK_SW=120, INK_SH=90 };

static inline int ink_gap(const uint8_t *a,const uint8_t *b) {
    int r=abs(a[0]-b[0]), g=abs(a[1]-b[1]), z=abs(a[2]-b[2]);
    return r>g ? (r>z?r:z) : (g>z?g:z);
}
static inline int ink_luma(const uint8_t *a) {
    return (a[0]+2*a[1]+a[2]+2)/4;
}
static inline int ink_detail(const uint8_t *a,int w) {
    int sum=0;
    for(int j=-3;j<=3;j++)
        for(int i=-3;i<=3;i++)
            sum+=ink_luma(a+3*INK_STEP*(j*w+i));
    return ink_luma(a)-(sum+24)/49;
}

// Vote for translations by correlating only high-contrast line details.
// Energy includes every moving sample to reject weak and diffuse peaks.
static int ink_motion(const uint8_t *a,const uint8_t *b,int w,int h,int *dx,int *dy) {
    if(w<240 || h<160 || w>4096 || h>4096 || w*h>2560*1440) return NO_TRACK;
    InkEdge l[INK_MAX],r[INK_MAX];
    int nl=0,nr=0,moving=0,still=0,total=0;
    int64_t el=0,er=0;
    for(int y=9;y<h-9;y+=INK_STEP) for(int x=9;x<w-9;x+=INK_STEP) {
        int k=3*(y*w+x);
        int d=ink_gap(a+k,b+k);
        total++;
        still+=d<=4;
        if(d<=35) continue;
        moving++;
        int u=ink_detail(a+k,w),v=ink_detail(b+k,w);
        el+=u*u;
        er+=v*v;
        if(abs(u)>35) { InkEdge e={x/INK_STEP,y/INK_STEP,u}; l[nl++]=e; }
        if(abs(v)>35) { InkEdge e={x/INK_STEP,y/INK_STEP,v}; r[nr++]=e; }
        if(nl==INK_MAX || nr==INK_MAX) return 0;
    }
    if(still*2<total || moving*3>total || nl<150 || nr<150) return 0;
    enum { columns=2*INK_SW+1, rows=2*INK_SH+1 };
    int *votes=(int*)calloc(columns*rows,sizeof(int));
    if(!votes) return 0;
    for(int i=0;i<nl;i++) {
        for(int j=0;j<nr;j++) {
            int x=r[j].x-l[i].x, y=r[j].y-l[i].y;
            if(abs(x)<=INK_SW && abs(y)<=INK_SH)
                votes[(y+INK_SH)*columns+x+INK_SW]+=l[i].value*r[j].value;
        }
    }
    int peak=0,other=0,px=0,py=0;
    for(int y=-INK_SH;y<=INK_SH;y++) for(int x=-INK_SW;x<=INK_SW;x++) {
        int value=votes[(y+INK_SH)*columns+x+INK_SW];
        if(x*x+y*y>36 && value>peak) {peak=value; px=x;py=y;}
    }
    for(int y=-INK_SH;y<=INK_SH;y++) for(int x=-INK_SW;x<=INK_SW;x++) {
        if(x*x+y*y<=36 || (abs(x-px)<=5 && abs(y-py)<=5)) continue;
        int value=votes[(y+INK_SH)*columns+x+INK_SW];
        if(value>other) other=value;
    }
    free(votes);
    // Weak correspondence is insufficient even for timing correction.
    // Direct patch recovery additionally needs a unique, large translation.
    if(peak<=0 || (double)peak*peak < 0.04*0.04*el*er) return NO_TRACK;
    *dx=px*INK_STEP;
    *dy=py*INK_STEP;
    return px*px+py*py>=20*20 && peak>=1.4*other ? RIGID : TRACKED;
}
