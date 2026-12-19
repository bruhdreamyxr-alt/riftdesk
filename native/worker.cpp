// Copyright RiftDesk contributors. Adapter to TNTwise RIFE 20250112 (MIT).
// One process per GPU/model. Raw RGB24 on stdout, diagnostics only on stderr.
#include <windows.h>
#include <wincodec.h>
#include <fcntl.h>
#include <io.h>
#include <cstdio>
#include <cstdlib>
#include <algorithm>
#include <memory>
#include <future>
#include <deque>
#include <vector>
#include <stdexcept>
#include "rife.h"
#include "command.h"
#include "pipeline.h"

using namespace ncnn;
using Bytes = std::vector<unsigned char>;
static void require(bool ok) { if (!ok) std::_Exit(3); }
static void read_data(void* p, size_t n) { require(!n || fread(p,1,n,stdin)==n); }
static void send_data(const void* p, size_t n) { require(fwrite(p,1,n,stdout)==n); }

template<class T> struct Com {
    T* ptr = nullptr;
    ~Com() { if (ptr) ptr->Release(); }
    T* operator->() const { return ptr; }
};
struct Frame {
    // A background pipe write may outlive the frame's GPU allocations.
    std::shared_ptr<Bytes> rgb = std::make_shared<Bytes>();
    VkMat pixels, features;
};
using Image = std::shared_ptr<Frame>;
static bool can_overlap(int w,int h) {
    // Reserve room for the iGPU, encoder and other apps. One extra RGB input,
    // one outgoing RGB buffer, and headroom for WIC's temporary allocations.
    MEMORYSTATUSEX memory{};
    memory.dwLength=sizeof(memory);
    const uint64_t reserve=2ull<<30;
    const uint64_t budget=uint64_t(w)*h*3*4;
    return GetActiveProcessorCount(ALL_PROCESSOR_GROUPS)>=4 &&
           GlobalMemoryStatusEx(&memory) && memory.ullAvailPhys>=reserve+budget &&
           memory.ullAvailPageFile>=reserve+budget &&
           !GetEnvironmentVariableW(L"RIFTDESK_SERIAL_IO",nullptr,0);
}
struct Arena {
    VkBlobAllocator blobs;
    VkStagingAllocator staging;
    Option opt;
    explicit Arena(RIFE& model) : blobs(model.vkdev), staging(model.vkdev), opt(model.flownet.opt) {
        opt.blob_vkallocator = opt.workspace_vkallocator = &blobs;
        opt.staging_vkallocator = &staging;
    }
    Extractor extractor(RIFE& model) {
        auto ex = model.flownet.create_extractor();
        ex.set_blob_vkallocator(&blobs);
        ex.set_workspace_vkallocator(&blobs);
        ex.set_staging_vkallocator(&staging);
        return ex;
    }
};
static void transform(VkCompute& cmd, Pipeline* kernel, const VkMat& src, const VkMat& dst) {
    std::vector<vk_constant_type> shape(6);
    shape[0].i=src.w; shape[1].i=src.h; shape[2].i=src.cstep;
    shape[3].i=dst.w; shape[4].i=dst.h; shape[5].i=dst.cstep;
    cmd.record_pipeline(kernel, std::vector<VkMat>{src,dst}, shape, dst);
}

// Only enabled on the SHA-pinned 4.26 graph. The encoder branches have identical weights.
// Record commands serially. Only submit/wait is asynchronous, with one allocator per lane.
struct Job {
    RIFE& net;
    int w,h,pw,ph;
    Arena input;
    std::vector<std::unique_ptr<Arena>> lanes;
    struct Output {
        Image a,b;
        Bytes rgb;
        Mat readback;
        std::unique_ptr<VkCompute> cmd;
        std::future<int> done; // wait before releasing a command buffer on exceptions
    };
    std::deque<Output> pending;
    bool overlap;
    std::future<void> writing;
    size_t active=0, turn=0;
    int predictions=0;
    Job(RIFE& model,int width,int height,int threads)
      : net(model),w(width),h(height),pw((w+63)/64*64),ph((h+63)/64*64),input(model),
        overlap(can_overlap(w,h)) {
        for(int i=0;i<threads;++i) lanes.emplace_back(new Arena(model));
    }
    Image load(IWICImagingFactory* factory,const std::wstring& folder,int i) {
        wchar_t name[32];
        swprintf(name,32,L"\\%08d.png",i+1);
        Com<IWICBitmapDecoder> decoder;
        Com<IWICBitmapFrameDecode> frame;
        Com<IWICBitmapSource> source;
        require(SUCCEEDED(factory->CreateDecoderFromFilename((folder+name).c_str(),nullptr,
                   GENERIC_READ,WICDecodeMetadataCacheOnDemand,&decoder.ptr)));
        require(SUCCEEDED(decoder->GetFrame(0,&frame.ptr)));
        UINT width=0,height=0;
        require(SUCCEEDED(frame->GetSize(&width,&height)) && width==w && height==h);
        require(SUCCEEDED(WICConvertBitmapSource(GUID_WICPixelFormat24bppRGB,frame.ptr,&source.ptr)));
        auto result=std::make_shared<Frame>();
        result->rgb->resize(w*h*3);
        require(SUCCEEDED(source->CopyPixels(nullptr,w*3,w*h*3,result->rgb->data())));
        return result;
    }
    void prepare(Image& img) {
        if (!img->features.empty()) return;
        VkCompute cmd(net.vkdev);
        VkMat uploaded;
        Mat raw(w,h,img->rgb->data(),size_t(3),1);
        cmd.record_clone(raw,uploaded,input.opt);
        img->pixels.create(pw,ph,3,size_t(2),1,&input.blobs);
        transform(cmd,net.rife_preproc,uploaded,img->pixels);
        auto ex=input.extractor(net);
        require(!ex.input("in0",img->pixels));
        require(!ex.extract("/encode/cnn3/ConvTranspose_output_0",img->features,cmd));
        require(!cmd.submit_and_wait() && !img->features.empty());
    }
    void drain() {
        auto& frame=pending.front();
        auto pixels=frame.a->rgb;
        if (frame.cmd) {
            require(frame.done.get()==0);
            pixels=std::make_shared<Bytes>(std::move(frame.rgb));
            --active;
        }
        pending.pop_front();
        // Keep all Vulkan ownership on this thread. Only immutable RGB bytes
        // cross to the pipe writer, and at most one write is in flight.
        if (writing.valid()) writing.get();
        if (overlap) {
            writing=std::async(std::launch::async,[pixels](){send_data(pixels->data(),pixels->size());});
        } else send_data(pixels->data(),pixels->size());
    }
    void output(Image left,Image right,float t) {
        while(pending.size()>=6 || (t>0 && active>=lanes.size())) drain();
        pending.emplace_back();
        auto& out=pending.back();
        out.a=left;
        if (t==0) return;
        out.b=right;
        prepare(left);
        prepare(right);
        Arena& lane=*lanes[turn++%lanes.size()];
        out.cmd.reset(new VkCompute(net.vkdev));
        auto& cmd=*out.cmd;
        VkMat step, result, cropped;
        step.create(pw,ph,1,size_t(2),1,&lane.blobs);
        std::vector<vk_constant_type> params(4);
        params[0].i=pw; params[1].i=ph; params[2].i=step.cstep; params[3].f=t;
        cmd.record_pipeline(net.rife_v4_timestep,std::vector<VkMat>{step},params,step);
        auto ex=lane.extractor(net);
        require(!ex.input("in0",left->pixels) && !ex.input("in1",right->pixels) && !ex.input("in2",step));
        require(!ex.input("/encode/cnn3/ConvTranspose_output_0",left->features));
        require(!ex.input("/encode/cnn3_1/ConvTranspose_output_0",right->features));
        require(!ex.extract("out0",result,cmd) && !result.empty());
        cropped.create(w,h,size_t(3),1,&lane.blobs);
        transform(cmd,net.rife_postproc,result,cropped);
        out.rgb.resize(w*h*3);
        out.readback=Mat(w,h,out.rgb.data(),size_t(3),1);
        cmd.record_clone(cropped,out.readback,lane.opt);
        out.done=std::async(std::launch::async,[&cmd](){return cmd.submit_and_wait();});
        ++active;
        ++predictions;
    }
    void run(IWICImagingFactory* factory,const std::wstring& path,int n,int target,const Bytes& holds) {
        Image left=load(factory,path,0);
        std::future<Image> prefetched;
        int j=0;
        const double scale=double(n)/target;
        for(int i=0;i<n;++i) {
            Image right=i+1<n ? (prefetched.valid() ? prefetched.get() : load(factory,path,i+1)) : left;
            if (overlap && i+2<n) {
                prefetched=std::async(std::launch::async,[this,factory,&path,index=i+2](){
                    // The factory and this CPU thread share the COM MTA.
                    require(SUCCEEDED(CoInitializeEx(nullptr,COINIT_MULTITHREADED)));
                    auto image=load(factory,path,index);
                    CoUninitialize();
                    return image;
                });
            }
            const bool same=(left==right || *left->rgb==*right->rgb);
            if(same) right=left;
            while(j<target) {
                float position=float(j*scale);
                // Cut holds follow the rational output grid, even when float rounds up.
                bool next=holds[j] ? int64_t(j)*n>=int64_t(i+1)*target : position>=i+1;
                if(next && i+1<n) break;
                output(left,right,same || holds[j] ? 0.f : position-i);
                ++j;
            }
            left=right;
        }
        while(!pending.empty()) drain();
        if (writing.valid()) writing.get();
        uint32_t summary[2]={0x52444631u,(uint32_t)predictions};
        send_data(summary,sizeof(summary));
        fflush(stdout);
    }
};
int wmain(int argc,wchar_t** argv) {
    SetErrorMode(SEM_FAILCRITICALERRORS|SEM_NOGPFAULTERRORBOX);
    _setmode(0,_O_BINARY); _setmode(1,_O_BINARY);
    if(argc!=3 || wcslen(argv[1])>229) return 2;
    {
        require(SUCCEEDED(CoInitializeEx(nullptr,COINIT_MULTITHREADED)));
        Com<IWICImagingFactory> factory;
        require(SUCCEEDED(CoCreateInstance(CLSID_WICImagingFactory,nullptr,CLSCTX_INPROC_SERVER,IID_PPV_ARGS(&factory.ptr))));
        require(create_gpu_instance()==0);
        int gpu=_wtoi(argv[2]);
        if(gpu<0) gpu=get_default_gpu_index();
        require(gpu>=0 && gpu<get_gpu_count());
        auto& info=get_gpu_info(gpu);
        uint32_t queues=info.compute_queue_count();
        require(queues && info.support_fp16_storage() && info.support_int8_storage());
        // RefineInput binds seven input buffers and one output. Let the host
        // fall back to the classic renderer on devices below these limits.
        VkPhysicalDeviceProperties props{};
        vkGetPhysicalDeviceProperties(info.physical_device(),&props);
        require(props.limits.maxPerStageDescriptorStorageBuffers>=8 &&
                props.limits.maxDescriptorSetStorageBuffers>=8);
        RIFE net(gpu,false,false,false,1,false,true,64);
        require(net.load(argv[1])==0 && net.flownet.opt.use_fp16_storage && net.flownet.opt.use_int8_storage);
        uint32_t hello[2]={0x52444630u,queues};
        send_data(hello,sizeof(hello)); fflush(stdout);
        int fields[6];
        while(fread(fields,1,sizeof(fields),stdin)==sizeof(fields)) {
            auto [w,h,n,target,workers,len]=fields;
            require(w>0 && h>0 && w<=16384 && h<=16384 && w*h<=16777216);
            require(n>=2 && target>=n && target<=60000 && target<=16*n);
            require(workers>=1 && workers<=2 && workers<=queues && len>0 && len<32768);
            std::wstring folder(len,L'\0');
            read_data(folder.data(),len*2);
            Bytes holds(target);
            read_data(holds.data(),target);
            Job(net,w,h,workers).run(factory.ptr,folder,n,target,holds);
        }
        return 0;
    }
}
