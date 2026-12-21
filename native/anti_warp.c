// Conservative local translations for cel animation. No resampling, colorspace
// conversion, or synthesis here. The two endpoints must agree on a source patch.
#include <stdint.h>
#include <stdlib.h>
#include <string.h>

typedef unsigned char byte;
enum { MAX_POINTS = 1600, SEARCH = 256, TILE = 16, HALO = 4, MOTIONS = 4 };
typedef struct { int x, y, sign; } Point;
typedef struct { Point center; int dx, dy; } Match;
typedef struct { int dx, dy, votes; } Motion;

static inline int diff(const byte *a, const byte *b) {
    return abs(a[0]-b[0]) + abs(a[1]-b[1]) + abs(a[2]-b[2]);
}

// Skip busy photographic frames before doing a full search. Flat colors may
// have small deviations from chroma subsampling and video compression.
static int flat_areas(const byte *a, int w, int h) {
    int flat=0, total=0;
    for (int y=9; y<h-10; y+=19)
        for (int x=9; x<w-10; x+=19) {
            const byte *p=a+3*(y*w+x);
            flat += diff(p,p+21)<=8 && diff(p,p+21*w)<=8 && diff(p,p-18)<=8;
            total++;
        }
    return flat*4 >= total;
}

// Select moving, high-contrast corners, not arbitrary points along a line.
static int corners(const byte *a, const byte *b, int w, int h, Point *out) {
    int n=0;
    // The displacement must be even, so alternate rows retain alignment.
    for (int y=12; y<h-12; y+=2) {
        for (int x=12; x<w-12; x+=2) {
            int idx=3*(y*w+x);
            const byte *p=a+idx;
            if (abs(p[1]-p[4])<40 && abs(p[1]-p[-2])<40) continue;
            int u=p[4]-p[-2], v=p[3*w+1]-p[1-3*w];
            if (abs(u)<40 || abs(v)<40 || diff(p,b+idx)<60) continue;
            if (n==MAX_POINTS) return 0; // ambiguous, excessively busy drawing
            out[n++]=(Point){x,y,(u>0)+2*(v>0)};
            x+=6;
        }
    }
    return n;
}

// A 23x23 sparse signature. Require a distinct winner and mutual agreement
// so repeated textures, disappearing features and similar objects abstain.
static int distance(const byte *a, const byte *b, int stride) {
    static const int d[]={-11,-4,-1,0,1,4,11};
    int s=0;
    for (int i=0;i<7;i++) {
        for (int j=0;j<7;j++) {
            int pos=d[i]*stride+3*d[j];
            s+=diff(a+pos,b+pos);
        }
        if (s>1150) break;
    }
    return s;
}

typedef struct { int best, next, index; } Rank;
static void vote(Rank *r, int score, int i) {
    if (score<r->best) {
        r->next=r->best;
        r->best=score;
        r->index=i;
    } else if (score<r->next) r->next=score;
}
static int reliable(Rank r) { return r.best<=735 && r.next>r.best*2+110; }

static int match_points(const byte *a, const byte *b, int w, int h, Match *matches) {
    Point pa[MAX_POINTS], pb[MAX_POINTS];
    Rank ra[MAX_POINTS], rb[MAX_POINTS];
    int na=corners(a,b,w,h,pa), nb=corners(b,a,w,h,pb);
    if (na<4 || nb<4) return 0;
    for (int i=0; i<na; i++) ra[i]=(Rank){2000,2000,-1};
    for (int i=0; i<nb; i++) rb[i]=(Rank){2000,2000,-1};
    for (int i=0;i<na;i++) {
        Point p=pa[i];
        const byte *s=a+3*(p.y*w+p.x);
        for (int j=0;j<nb;j++) {
            Point q=pb[j];
            int dx=q.x-p.x, dy=q.y-p.y;
            if (q.sign!=p.sign || abs(dx)>SEARCH || abs(dy)>SEARCH) continue;
            const byte *t=b+3*(q.y*w+q.x);
            if (diff(s,t)>48) continue;
            int score=distance(s,t,3*w);
            vote(&ra[i],score,j);
            vote(&rb[j],score,i);
        }
    }
    int n=0;
    for (int i=0;i<na;i++) {
        if (!reliable(ra[i])) continue;
        int j=ra[i].index;
        if (rb[j].index!=i || !reliable(rb[j])) continue;
        Point p=pa[i], q=pb[j];
        int dx=q.x-p.x, dy=q.y-p.y;
        if (dx%2 || dy%2 || abs(dx)+abs(dy)<4) continue;
        matches[n++]=(Match){{p.x+dx/2,p.y+dy/2,0},dx/2,dy/2};
    }
    return n;
}

static int motions(const Match *matches, int n, Motion *out) {
    int count=0;
    for (int i=0;i<n;i++) {
        int dx=matches[i].dx, dy=matches[i].dy;
        int j=0;
        while (j<count && (out[j].dx!=dx || out[j].dy!=dy)) j++;
        if (j==count) out[count++]=(Motion){dx,dy,0};
        out[j].votes++;
    }
    int k=0;
    while (k<count && k<MOTIONS) {
        int best=k;
        for (int i=k+1;i<count;i++) if (out[i].votes>out[best].votes) best=i;
        if (out[best].votes<4) break;
        Motion tmp=out[best]; out[best]=out[k]; out[k++]=tmp;
    }
    return k;
}

static int supported(const Match *m, int n, Motion v, int x, int y) {
    int count=0, spread=0, fx=0, fy=0;
    for (int i=0;i<n;i++) {
        int ax=m[i].center.x-x, ay=m[i].center.y-y;
        if (m[i].dx!=v.dx || m[i].dy!=v.dy) {
            // Reserve a wider margin for objects moving toward each other.
            if (abs(ax)<=64+abs(m[i].dx-v.dx) &&
                abs(ay)<=64+abs(m[i].dy-v.dy)) return 0;
            continue;
        }
        if (abs(ax)>112 || abs(ay)>112) continue;
        if (!count++) { fx=ax; fy=ay; }
        else if (abs(ax-fx)+abs(ay-fy)>=24) spread=1;
    }
    return count>=3 && spread;
}

// A recurring motif can match across a cut. Reject the pair if too much
// of the frame cannot be explained by still pixels or the proposed motion.
static int consistent_scene(const byte *a,const byte *b,int w,int h,Motion *m,int k) {
    int total=0, unexplained=0;
    for (int y=7;y<h;y+=17) for (int x=7;x<w;x+=17) {
        total++;
        const byte *l=a+3*(y*w+x);
        if (diff(l,b+3*(y*w+x))<=30) continue;
        int ok=0;
        for (int j=0;j<k;j++) {
            int u=x+2*m[j].dx, v=y+2*m[j].dy;
            if (u>=0 && u<w && v>=0 && v<h && diff(l,b+3*(v*w+u))<=30) {
                ok=1;
                break;
            }
        }
        unexplained+=!ok;
    }
    return 5*unexplained < total;
}

// Validate a dense halo around each tile. Reject occlusions and any motion
// that fails to explain the endpoints better than a stationary patch.
static int agrees(const byte *a, const byte *b, int step, int offset) {
    int error=0, moving=0, edge=0;
    for (int y=-HALO;y<TILE+HALO;y++)
        for (int x=-HALO;x<TILE+HALO;x++) {
            int i=y*step+3*x;
            const byte *l=a+i-offset, *r=b+i+offset;
            int e=diff(l,r);
            if (e>66) return 0;
            error+=e;
            if (x>=0 && y>=0 && x<TILE && y<TILE) {
                moving+=diff(l,b+i-offset)>90 && diff(r,a+i+offset)>90;
                edge+=diff(l,l+3)>90 || diff(l,l+step)>90;
            }
        }
    return error<=12*(TILE+2*HALO)*(TILE+2*HALO) && moving>=8 && edge>=4;
}

// A drawing can move against a textured, locked-off background. The rigid
// translation detector deliberately abstains there. Restore only small
// deviations at edges with matching endpoints and strong local agreement.
static int anchor_background(const byte *a, byte *mid, const byte *b, int w, int h) {
    const int step=w*3;
    int equal=0, changed=0, total=0;
    for (int y=9; y<h-10; y+=19)
        for (int x=9; x<w-10; x+=19) {
            int p=y*step+3*x;
            equal+=diff(a+p,b+p)==0;
            total++;
        }
    if (equal*2<total) return 0;
    for (int y=6;y<h-6;y++) for (int x=6;x<w-6;x++) {
        int p=y*step+3*x;
        if (diff(a+p,b+p)!=0) continue;
        int d=diff(a+p,mid+p);
        if (d<9 || d>75) continue;
        int lo=255, hi=0, votes=0, near=0;
        for (int j=-6;j<=6;j+=3) for (int i=-6;i<=6;i+=3) {
            int k=p+j*step+3*i;
            if (diff(a+k,b+k)>4) continue;
            near+=diff(a+k,mid+k)<=8;
            int v=(a[k]+2*a[k+1]+a[k+2])/4;
            if (v<lo) lo=v;
            if (v>hi) hi=v;
            votes++;
        }
        if (votes>=24 && near>=18 && hi-lo>=30) {
            memcpy(mid+p,a+p,3);
            changed++;
        }
    }
    return changed;
}

// Only write changed pixels to a private copy of the generated frame.
__declspec(dllexport) int repair_rgb(const byte *a, byte *mid, const byte *b, int w, int h) {
    if (!a || !mid || !b || w<64 || h<64 || w>16384 || h>16384 ||
        w*h>2560*1440) return 0;
    if (!flat_areas(a,w,h)) return anchor_background(a,mid,b,w,h);
    Match matches[MAX_POINTS];
    Motion modes[MAX_POINTS];
    int n=match_points(a,b,w,h,matches);
    int k=motions(matches,n,modes);
    if (!k || !consistent_scene(a,b,w,h,modes,k)) return 0;
    int changed=0;
    int left=w, right=0, top=h, bottom=0;
    for (int i=0;i<n;i++) {
        Point c=matches[i].center;
        if (c.x<left) left=c.x;
        if (c.x>right) right=c.x;
        if (c.y<top) top=c.y;
        if (c.y>bottom) bottom=c.y;
    }
    for (int y=HALO;y+TILE+HALO<=h;y+=TILE) {
        if (y+TILE/2<top-112 || y+TILE/2>bottom+112) continue;
        for (int x=HALO;x+TILE+HALO<=w;x+=TILE) {
            if (x+TILE/2<left-112 || x+TILE/2>right+112) continue;
            int base=3*(y*w+x), selected=0;
            for (int i=0;i<k;i++) {
                Motion v=modes[i];
                int mx=HALO+abs(v.dx), my=HALO+abs(v.dy);
                if (x<mx || y<my || x+TILE+mx>w || y+TILE+my>h ||
                    !supported(matches,n,v,x+TILE/2,y+TILE/2)) continue;
                int offset=3*(v.dy*w+v.dx);
                if (!agrees(a+base,b+base,3*w,offset)) continue;
                if (selected) { selected=0; break; }
                selected=offset;
            }
            if (!selected) continue;
            for (int j=0;j<TILE;j++) for (int i=0;i<TILE;i++) {
                int p=base+3*(j*w+i);
                const byte *l=a+p-selected, *r=b+p+selected;
                if (diff(l,r)<=12 && diff(l,mid+p)>36 && diff(r,mid+p)>36 &&
                    diff(l,b+p-selected)>36 && diff(r,a+p+selected)>36) {
                    memcpy(mid+p,l,3);
                    changed++;
                }
            }
        }
    }
    return changed;
}
