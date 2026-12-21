// Fuse the four low-resolution block outputs with their flow updates.
#include "rife_ops.h"
#include "command.h"
using namespace ncnn;
static const char flowShader[] = R"glsl(
#version 450
#extension GL_EXT_shader_16bit_storage: require
layout(constant_id=0) const int scale=2;
layout(binding=0) readonly buffer Raw { sfp src[]; };
layout(binding=1) readonly buffer Accum { sfpvec4 previous[]; };
layout(binding=2) writeonly buffer Auxiliary { sfp aux[]; };
layout(binding=3) writeonly buffer Motion { sfpvec4 flow[]; };
layout(push_constant) uniform parameter {int w; int h; int stride; int auxstride;} p;

float upsample(int pos, vec2 t) {
    vec2 left=vec2(src[pos],src[pos+p.w]);
    vec2 right=vec2(src[pos+1],src[pos+p.w+1]);
    vec2 ab=left*(1.-t.x)+right*t.x;
    return ab.x*(1.-t.y)+ab.y*t.y;
}
void main() {
    ivec3 q=ivec3(gl_GlobalInvocationID);
    int spacing=max(1,scale/4);
    ivec2 full=ivec2(p.w,p.h)*scale;
    ivec2 dims=q.z==0 ? full : full/spacing;
    if(q.x>=dims.x || q.y>=dims.y || q.z>=10) return;
    // RefineInput samples the central 2x2 of each subsequent downsample
    // region. Keep their nine auxiliary channels densely, with no averaging.
    ivec2 xy=q.xy;
    if(q.z!=0 && spacing>1) xy=(xy/2)*(2*spacing)+(spacing-1)+(xy%2);
    vec2 samplePos=(vec2(xy)+0.5)/float(scale)-0.5;
    ivec2 base=ivec2(floor(samplePos));
    ivec2 limit=ivec2(p.w,p.h)-2;
    vec2 t=samplePos-vec2(base);
    t=mix(t,vec2(0.),lessThan(base,ivec2(0)));
    t=mix(t,vec2(1.),greaterThan(base,limit));
    base=clamp(base,ivec2(0),limit);
    int pos=base.y*p.w+base.x;
    int i=q.y*dims.x+q.x;
    if(q.z==0) {
        vec4 delta=vec4(upsample(pos,t),upsample(pos+p.stride,t),
                        upsample(pos+2*p.stride,t),upsample(pos+3*p.stride,t));
        // Preserve the original Interp store and arithmetic in Eltwise.
        delta=vec4(unpackHalf2x16(packHalf2x16(delta.xy)),unpackHalf2x16(packHalf2x16(delta.zw)));
        vec4 value=delta*float(scale);
        if(scale!=16) value=vec4(previous[i])+value;
        flow[i]=sfpvec4(value);
    } else {
        aux[(q.z-1)*p.auxstride+i]=sfp(upsample(pos+(q.z+3)*p.stride,t));
    }
}
)glsl";

class FlowUpdate : public Layer {
    Pipeline* kernel = nullptr;
    int scale = 0;
public:
    FlowUpdate() {support_vulkan=true;}
    int load_param(const ParamDict& pd) override {
        scale=pd.get(0,0);
        return scale==16 || scale==8 || scale==4 || scale==2 ? 0 : -1;
    }
    int create_pipeline(const Option& opt) override {
        if (!vkdev) return 0;
        static std::vector<uint32_t> code;
        static Mutex mutex;
        MutexLockGuard guard(mutex);
        if (code.empty() && compile_spirv_module(flowShader,sizeof(flowShader)-1,opt,code)) return -1;
        kernel=new Pipeline(vkdev);
        kernel->set_optimal_local_size_xyz(16,4,1);
        std::vector<vk_specialization_type> spec(1);
        spec[0].i=scale;
        return kernel->create(code.data(),code.size()*4,spec);
    }
    int destroy_pipeline(const Option&) override {delete kernel; kernel=nullptr; return 0;}
    int forward(const std::vector<VkMat>& inputs,std::vector<VkMat>& outputs,
                VkCompute& cmd,const Option& opt) const override {
        if (inputs.size()!=(scale==16 ? 1u : 2u) || outputs.size()!=2) return -1;
        const auto& a=inputs[0];
        if (a.w<2 || a.h<2 || a.elempack!=1 || a.elemsize!=2 || a.c!=13) return -1;
        int w=a.w*scale, h=a.h*scale, spacing=scale>=4 ? scale/4 : 1;
        const auto& prev=inputs.back();
        if (scale!=16 && (prev.w!=w || prev.h!=h || prev.elempack!=4 || prev.elemsize!=8 || prev.c!=1)) return -1;
        auto& aux=outputs[0];
        auto& flow=outputs[1];
        aux.create(w/spacing,h/spacing,9,size_t(2),1,opt.blob_vkallocator);
        flow.create(w,h,1,size_t(8),4,opt.blob_vkallocator);
        if (aux.empty() || flow.empty()) return -100;
        std::vector<vk_constant_type> shape(4);
        shape[0].i=a.w; shape[1].i=a.h; shape[2].i=a.cstep; shape[3].i=aux.cstep;
        cmd.record_pipeline(kernel,std::vector<VkMat>{a,prev,aux,flow},{},shape,Mat(w,h,10,(void*)0));
        return 0;
    }
};
DEFINE_LAYER_CREATOR(FlowUpdate)
