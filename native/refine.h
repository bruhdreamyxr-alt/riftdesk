// RIFE 4.26 refinement inputs. Equivalent to the pinned Crop -> Warp ->
// Concat -> Interp -> Concat graph. All coordinates refer to padded images.
#include "rife_ops.h"
#include "command.h"
using namespace ncnn;
static const char refineShader[] = R"glsl(
#version 450
#extension GL_EXT_shader_16bit_storage: require
layout(constant_id=0) const int scale=1;
layout(binding=0) readonly buffer Left { sfp leftRGB[]; };
layout(binding=1) readonly buffer Right { sfp rightRGB[]; };
layout(binding=2) readonly buffer LeftEncoded { sfpvec4 leftFeatures[]; };
layout(binding=3) readonly buffer RightEncoded { sfpvec4 rightFeatures[]; };
layout(binding=4) readonly buffer Time { sfp timestep[]; };
layout(binding=5) readonly buffer Previous { sfp prev[]; };
layout(binding=6) readonly buffer Flow { sfpvec4 flow[]; };
layout(binding=7) writeonly buffer Result { sfpvec4 result[]; };
layout(push_constant) uniform parameter {int w; int h; int stride; int outstride;} p;

vec4 rounded(vec4 v) {
    return vec4(unpackHalf2x16(packHalf2x16(v.xy)),unpackHalf2x16(packHalf2x16(v.zw)));
}
vec3 rgb(int i, bool right) {
    if (right) return vec3(rightRGB[i],rightRGB[i+p.stride],rightRGB[i+2*p.stride]);
    return vec3(leftRGB[i],leftRGB[i+p.stride],leftRGB[i+2*p.stride]);
}
vec4 features(int i, bool right) {
    return right ? vec4(rightFeatures[i]) : vec4(leftFeatures[i]);
}
void warp(vec2 pos, bool right, out vec3 color, out vec4 encoded) {
    ivec2 base=ivec2(floor(pos));
    ivec2 limit=ivec2(p.w-1,p.h-1);
    ivec2 lo=clamp(base,ivec2(0),limit);
    ivec2 hi=clamp(base+1,ivec2(0),limit);
    vec2 t=pos-vec2(lo);
    int a=lo.y*p.w+lo.x, b=lo.y*p.w+hi.x, c=hi.y*p.w+lo.x, d=hi.y*p.w+hi.x;
    vec3 u=rgb(a,right)*(1.-t.x)+rgb(b,right)*t.x;
    vec3 v=rgb(c,right)*(1.-t.x)+rgb(d,right)*t.x;
    color=rounded(vec4(u*(1.-t.y)+v*t.y,0.)).xyz;
    vec4 m=features(a,right)*(1.-t.x)+features(b,right)*t.x;
    vec4 n=features(c,right)*(1.-t.x)+features(d,right)*t.x;
    encoded=rounded(m*(1.-t.y)+n*t.y);
}
void gatherPixel(ivec2 xy, out vec4 channels[7]) {
    int i=xy.y*p.w+xy.x;
    vec4 motion=vec4(flow[i]);
    vec3 l,r;
    vec4 a,b;
    warp(vec2(xy)+motion.xy,false,l,a);
    warp(vec2(xy)+motion.zw,true,r,b);
    channels[0]=vec4(l,r.x);
    channels[1]=vec4(r.yz,a.xy);
    channels[2]=vec4(a.zw,b.xy);
    int spacing=max(1,scale/2);
    int j=(xy.y/spacing)*(p.w/spacing)+xy.x/spacing;
    int plane=p.stride/(spacing*spacing);
    channels[3]=vec4(b.zw,timestep[i],prev[j]);
    channels[4]=vec4(prev[j+1*plane],prev[j+2*plane],prev[j+3*plane],prev[j+4*plane]);
    channels[5]=vec4(prev[j+5*plane],prev[j+6*plane],prev[j+7*plane],prev[j+8*plane]);
    channels[6]=motion;
}
void main() {
    ivec2 q=ivec2(gl_GlobalInvocationID.xy);
    if(q.x>=p.w/scale || q.y>=p.h/scale) return;
    int outIndex=q.y*(p.w/scale)+q.x;
    vec4 a[7];
    if (scale==1) {
        gatherPixel(q,a);
    } else {
        // NCNN bilinear resize uses half-pixel centers. For exact 2x, 4x
        // and 8x downsampling its four weights are always 0.5 on each axis.
        ivec2 xy=q*scale+(scale/2-1);
        vec4 b[7],c[7],d[7];
        gatherPixel(xy,a);
        gatherPixel(xy+ivec2(1,0),b);
        gatherPixel(xy+ivec2(0,1),c);
        gatherPixel(xy+ivec2(1,1),d);
        for(int k=0;k<7;++k) {
            vec4 u=a[k]*.5+b[k]*.5;
            vec4 v=c[k]*.5+d[k]*.5;
            a[k]=u*.5+v*.5;
        }
        a[6]=rounded(a[6])/float(scale);
    }
    for(int k=0;k<7;++k) result[outIndex+k*p.outstride]=sfpvec4(a[k]);
}
)glsl";

class RefineInput : public Layer {
    Pipeline* kernel = nullptr;
    int scale = 1;
public:
    RefineInput() {support_vulkan=true;}
    int load_param(const ParamDict& pd) override {
        scale=pd.get(0,0);
        return scale==1 || scale==2 || scale==4 || scale==8 ? 0 : -1;
    }
    int create_pipeline(const Option& opt) override {
        if (!vkdev) return 0;
        static std::vector<uint32_t> code;
        static Mutex mutex;
        MutexLockGuard guard(mutex);
        if (code.empty() && compile_spirv_module(refineShader,sizeof(refineShader)-1,opt,code)) return -1;
        kernel=new Pipeline(vkdev);
        kernel->set_optimal_local_size_xyz(8,8,1);
        std::vector<vk_specialization_type> spec(1);
        spec[0].i=scale;
        return kernel->create(code.data(),code.size()*4,spec);
    }
    int destroy_pipeline(const Option&) override {delete kernel; kernel=nullptr; return 0;}
    int forward(const std::vector<VkMat>& inputs,std::vector<VkMat>& outputs,
                VkCompute& cmd,const Option& opt) const override {
        static constexpr int packs[]={1,1,4,4,1,1,4};
        static constexpr int channels[]={3,3,1,1,1,9,1};
        if (inputs.size()!=7 || outputs.size()!=1) return -1;
        const auto& a=inputs[0];
        if (a.w%scale || a.h%scale) return -1;
        for (int i=0;i<7;++i) {
            const auto& b=inputs[i];
            int spacing=i==5 && scale>2 ? scale/2 : 1;
            if (b.w*spacing!=a.w || b.h*spacing!=a.h || b.cstep*spacing*spacing!=a.cstep
                || b.c!=channels[i]
                || b.elempack!=packs[i] || b.elemsize!=2u*packs[i]) return -1;
        }
        auto& out=outputs[0];
        out.create(a.w/scale,a.h/scale,7,size_t(8),4,opt.blob_vkallocator);
        if (out.empty()) return -100;
        auto bindings=inputs;
        bindings.push_back(out);
        std::vector<vk_constant_type> shape(4);
        shape[0].i=a.w; shape[1].i=a.h; shape[2].i=a.cstep; shape[3].i=out.cstep;
        cmd.record_pipeline(kernel,bindings,{},shape,Mat(out.w,out.h,1,(void*)0));
        return 0;
    }
};
DEFINE_LAYER_CREATOR(RefineInput)
