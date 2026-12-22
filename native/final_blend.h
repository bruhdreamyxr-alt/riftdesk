// Pinned RIFE 4.26 final flow, two warps and mask blend in a single dispatch.
// Match the original intermediate half stores, including the mask complement.
#include "rife_ops.h"
#include "command.h"
using namespace ncnn;
extern thread_local float riftMaskSlope;
static const char finalShader[] = R"glsl(
#version 450
#extension GL_EXT_shader_16bit_storage: require
layout(binding=0) readonly buffer Left { sfp leftRGB[]; };
layout(binding=1) readonly buffer Right { sfp rightRGB[]; };
layout(binding=2) readonly buffer Previous { sfpvec4 motion[]; };
layout(binding=3) readonly buffer Delta { sfpvec4 delta[]; };
layout(binding=4) writeonly buffer Result { sfp result[]; };
layout(push_constant) uniform parameter { int w; int h; int stride; int halfstride; float slope; } p;
vec2 store2(vec2 x) { return unpackHalf2x16(packHalf2x16(x)); }
vec3 store3(vec3 x) { return vec3(store2(x.xy),store2(x.zz).x); }
vec3 rgb(int i, bool right) {
    if (right) return vec3(rightRGB[i],rightRGB[i+p.stride],rightRGB[i+2*p.stride]);
    return vec3(leftRGB[i],leftRGB[i+p.stride],leftRGB[i+2*p.stride]);
}
vec3 warp(vec2 pos, bool right) {
    ivec2 base=ivec2(floor(pos)), limit=ivec2(p.w-1,p.h-1);
    ivec2 lo=clamp(base,ivec2(0),limit), hi=clamp(base+1,ivec2(0),limit);
    vec2 t=pos-vec2(lo);
    int a=lo.y*p.w+lo.x, b=lo.y*p.w+hi.x, c=hi.y*p.w+lo.x, d=hi.y*p.w+hi.x;
    vec3 u=rgb(a,right)*(1.-t.x)+rgb(b,right)*t.x;
    vec3 v=rgb(c,right)*(1.-t.x)+rgb(d,right)*t.x;
    return store3(u*(1.-t.y)+v*t.y);
}
void main() {
    ivec2 q=ivec2(gl_GlobalInvocationID.xy);
    if (q.x>=p.w || q.y>=p.h) return;
    int i=q.y*p.w+q.x;
    int j=(q.y/2)*(p.w/2)+q.x/2;
    int k=(q.y%2)*2+q.x%2;
    vec4 flow=vec4(motion[i])+vec4(vec4(delta[j])[k],vec4(delta[j+p.halfstride])[k],
        vec4(delta[j+2*p.halfstride])[k],vec4(delta[j+3*p.halfstride])[k]);
    float logit=vec4(delta[j+4*p.halfstride])[k];
    float m=store2(vec2(1./(1.+exp(-logit*p.slope)))).x;
    float inv=store2(vec2(1.-m)).x;
    vec3 l=warp(vec2(q)+store2(flow.xy),false);
    vec3 r=warp(vec2(q)+store2(flow.zw),true);
    vec3 value=store3(l*m)+store3(r*inv);
    result[i]=sfp(value.x);
    result[i+p.stride]=sfp(value.y);
    result[i+2*p.stride]=sfp(value.z);
}
)glsl";
class FinalBlend : public Layer {
    Pipeline* kernel = nullptr;
public:
    FinalBlend() {support_vulkan=true;}
    int create_pipeline(const Option& opt) override {
        if (!vkdev) return 0;
        std::vector<uint32_t> code;
        if (compile_spirv_module(finalShader,sizeof(finalShader)-1,opt,code)) return -1;
        kernel=new Pipeline(vkdev);
        kernel->set_optimal_local_size_xyz(8,8,1);
        return kernel->create(code.data(),code.size()*4,{});
    }
    int destroy_pipeline(const Option&) override {delete kernel; kernel=nullptr; return 0;}
    int forward(const std::vector<VkMat>& inputs,std::vector<VkMat>& outputs,
                VkCompute& cmd,const Option& opt) const override {
        if (inputs.size()!=4 || outputs.size()!=1) return -1;
        const auto& a=inputs[0];
        for (int i=0;i<4;++i) {
            const auto& b=inputs[i];
            const int scale=i==3 ? 2 : 1;
            const int pack=i<2 ? 1 : 4;
            if (b.w*scale!=a.w || b.h*scale!=a.h || (i!=3 && b.cstep!=a.cstep)
                || (i==3 ? (b.c!=5 && b.c!=13) : b.c!=(i<2 ? 3 : 1)) || b.elempack!=pack || b.elemsize!=2u*pack) return -1;
        }
        auto& out=outputs[0];
        out.create(a.w,a.h,3,size_t(2),1,opt.blob_vkallocator);
        if (out.empty() || out.cstep!=a.cstep) return -100;
        auto bindings=inputs;
        bindings.push_back(out);
        std::vector<vk_constant_type> shape(5);
        shape[0].i=a.w; shape[1].i=a.h; shape[2].i=a.cstep; shape[3].i=inputs[3].cstep;
        shape[4].f=riftMaskSlope;
        cmd.record_pipeline(kernel,bindings,{},shape,Mat(a.w,a.h,1,(void*)0));
        return 0;
    }
};
DEFINE_LAYER_CREATOR(FinalBlend)
