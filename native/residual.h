// One dispatch replaces three memory passes. Keep both original FP16 storage
// boundaries between FP32 operations. The weights and activation stay unchanged.
#include "rife_ops.h"
#include "command.h"
#include "residual_graph.h"
using namespace ncnn;
static const char residualShader[] = R"glsl(
#version 450
#extension GL_EXT_shader_16bit_storage: require
layout(binding=0) readonly buffer A { sfpvec4 a[]; };
layout(binding=1) readonly buffer B { sfpvec4 b[]; };
layout(binding=2) readonly buffer X { sfpvec4 x[]; };
layout(binding=3) writeonly buffer Y { sfpvec4 y[]; };
layout(push_constant) uniform parameter {int w; int h; int c; int stride; int bstride;} d;
vec4 storeAndLoad(vec4 v) {
    return vec4(unpackHalf2x16(packHalf2x16(v.xy)),unpackHalf2x16(packHalf2x16(v.zw)));
}
void main() {
    ivec3 q=ivec3(gl_GlobalInvocationID);
    if(q.x>=d.w || q.y>=d.h || q.z>=d.c) return;
    int i=q.z*d.stride + q.y*d.w + q.x;
    precise vec4 m=vec4(a[i])*vec4(b[q.z*d.bstride]);
    precise vec4 sum=storeAndLoad(m)+vec4(x[i]);
    vec4 v=storeAndLoad(sum);
    y[i]=sfpvec4(mix(v,v*0.2,lessThan(v,vec4(0.))));
}
)glsl";
class Residual : public Layer {
    Pipeline* kernel = nullptr;
public:
    Residual() {support_vulkan=true;}
    int create_pipeline(const Option& opt) override {
        if (!vkdev) return 0;
        static std::vector<uint32_t> code;
        static Mutex mutex;
        MutexLockGuard guard(mutex);
        if (code.empty() && compile_spirv_module(residualShader,sizeof(residualShader)-1,opt,code)) return -1;
        kernel=new Pipeline(vkdev);
        kernel->set_optimal_local_size_xyz(8,8,1);
        return kernel->create(code.data(),code.size()*4,{});
    }
    int destroy_pipeline(const Option&) override {delete kernel; kernel=nullptr; return 0;}
    int forward(const std::vector<VkMat>& inputs,std::vector<VkMat>& outputs,
                VkCompute& cmd,const Option& opt) const override {
        const auto& a=inputs[0];
        if (a.elempack!=4 || a.elemsize!=8 || inputs[1].c!=a.c || inputs[1].elempack!=4
            || inputs[2].elempack!=4 || inputs[2].cstep!=a.cstep) return -1;
        auto& out=outputs[0];
        out.create_like(a,opt.blob_vkallocator);
        if (out.empty()) return -100;
        std::vector<vk_constant_type> shape(5);
        shape[0].i=a.w; shape[1].i=a.h; shape[2].i=a.c; shape[3].i=a.cstep; shape[4].i=inputs[1].cstep;
        cmd.record_pipeline(kernel,std::vector<VkMat>{a,inputs[1],inputs[2],out},shape,out);
        return 0;
    }
};
DEFINE_LAYER_CREATOR(Residual)
