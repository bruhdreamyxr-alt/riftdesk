// Copyright RiftDesk contributors. Adapter to TNTwise RIFE 20250112 (MIT).
// One process per GPU/model. Raw RGB24 on stdout, diagnostics only on stderr.
#include <windows.h>
#include <wincodec.h>
#include <fcntl.h>
#include <io.h>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <algorithm>
#include <memory>
#include <future>
#include <thread>
#include <mutex>
#include <condition_variable>
#include <deque>
#include <vector>
#include <stdexcept>
#include "rife.h"
#include "command.h"
#include "pipeline.h"
#include "ink_motion.h"
#include "cadence.h"

using namespace ncnn;
using Bytes = std::vector<unsigned char>;
// The layer records this value into the current command buffer, before the
// asynchronous GPU submission. Set it for every prediction, even on reuse.
thread_local float riftMaskSlope = 1.f;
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
// Number of CPU RGB frames outstanding, including decodes still in flight.
// Preserve serial I/O under memory pressure or when requested for comparison.
static int prefetch_depth(int w,int h) {
    MEMORYSTATUSEX memory{};
    memory.dwLength=sizeof(memory);
    const auto cpus=GetActiveProcessorCount(ALL_PROCESSOR_GROUPS);
    const uint64_t frame=uint64_t(w)*h*3;
    if (cpus<4 || GetEnvironmentVariableW(L"RIFTDESK_SERIAL_IO",nullptr,0) ||
        !GlobalMemoryStatusEx(&memory)) return 0;
    const auto available=(std::min)(memory.ullAvailPhys,memory.ullAvailPageFile);
    // Allow for outgoing RGB and WIC working storage as well as queued inputs.
    if (cpus>=6 && available >= (3ull<<30)+8*frame) return 3;
    return available >= (2ull<<30)+4*frame ? 1 : 0;
}
struct Arena {
    VkBlobAllocator blobs;
    VkStagingAllocator staging;
    Option opt;
    // Read-only model input. Reuse only after the previous submission of
    // this lane has completed, and only for the exact same float timestamp.
    VkMat timestep;
    float timestamp = -1.f;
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
    // Keep the mapped upload range separate from the allocator's temporaries.
    // It is consumed only by preproc, never by the inference lanes.
    VkMat mappedUpload;
    std::vector<std::unique_ptr<Arena>> lanes;
    struct Output {
        Image a,b;
        Bytes rgb;
        uint8_t tag=0;
        Mat readback;
        std::unique_ptr<VkCompute> cmd;
        std::future<int> done; // wait before releasing a command buffer on exceptions
    };
    std::deque<Output> pending;
    const int lookahead;
    std::future<void> writing;
    size_t active=0, turn=0;
    int predictions=0;
    bool cadence=false;
    Job(RIFE& model,int width,int height,int threads)
      : net(model),w(width),h(height),pw((w+63)/64*64),ph((h+63)/64*64),input(model),
        lookahead(prefetch_depth(w,h)) {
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
    void prepare(Image& img,VkCompute* joined=nullptr) {
        if (!img->features.empty()) return;
        if (!joined) {
            VkCompute cmd(net.vkdev);
            prepare(img,&cmd);
            require(!cmd.submit_and_wait());
            return;
        }
        VkCompute& cmd=*joined;
        VkMat uploaded;
        Mat raw(w,h,img->rgb->data(),size_t(3),1);
        // On coherent unified memory the shader can read the host copy
        // directly. The preceding upload has already completed: standalone
        // prepares wait here, and a joined prepare is restricted to one lane
        // and one new image per submission (the next prediction drains it).
        if (net.vkdev->info.type()==1 && input.blobs.mappable && input.blobs.coherent) {
            if (mappedUpload.empty()) mappedUpload.create_like(raw,&input.blobs);
            if (!mappedUpload.empty() && mappedUpload.data->mapped_ptr) {
                std::memcpy(mappedUpload.mapped_ptr(),raw.data,img->rgb->size());
                // Same state as NCNN's host-written staging buffer. NCNN
                // records the HOST_WRITE -> COMPUTE barrier in transform().
                mappedUpload.data->access_flags=VK_ACCESS_HOST_WRITE_BIT;
                mappedUpload.data->stage_flags=VK_PIPELINE_STAGE_HOST_BIT;
                uploaded=mappedUpload;
            }
        }
        if (uploaded.empty()) cmd.record_clone(raw,uploaded,input.opt);
        require(!uploaded.empty());
        img->pixels.create(pw,ph,3,size_t(2),1,&input.blobs);
        transform(cmd,net.rife_preproc,uploaded,img->pixels);
        auto ex=input.extractor(net);
        require(!ex.input("in0",img->pixels));
        require(!ex.extract("/encode/cnn3/ConvTranspose_output_0",img->features,cmd));
        require(!img->features.empty());
    }
    void drain() {
        auto& frame=pending.front();
        auto pixels=frame.a->rgb;
        if (frame.cmd) {
            require(frame.done.get()==0);
            pixels=std::make_shared<Bytes>(std::move(frame.rgb));
            --active;
        }
        const uint8_t tag=frame.tag;
        const bool tagged=cadence;
        pending.pop_front();
        // Keep all Vulkan ownership on this thread. Only immutable RGB bytes
        // cross to the pipe writer, and at most one write is in flight.
        if (writing.valid()) writing.get();
        if (lookahead) {
            writing=std::async(std::launch::async,[pixels,tag,tagged](){if(tagged)send_data(&tag,1);send_data(pixels->data(),pixels->size());});
        } else {if(tagged)send_data(&tag,1);send_data(pixels->data(),pixels->size());}
    }
    void output(Image left,Image right,float t,bool tracked,bool changed=false) {
        while(pending.size()>=6 || (t>0 && active>=lanes.size())) drain();
        pending.emplace_back();
        auto& out=pending.back();
        out.a=left;
        out.tag=changed?1:0;
        if (t==0) return;
        out.b=right;
        prepare(left);
        Arena& lane=*lanes[turn++%lanes.size()];
        out.cmd.reset(new VkCompute(net.vkdev));
        auto& cmd=*out.cmd;
        // In single-lane mode the next prediction must wait for this one.
        // Record the fresh frame's feature pass directly before the flow pass,
        // avoiding a separate submit and fence wait. Multiple lanes can share
        // features across queues, so they still wait for a standalone prepare.
        prepare(right,lanes.size()==1 ? &cmd : nullptr);
        VkMat result, cropped;
        auto& step=lane.timestep;
        if (step.empty() || lane.timestamp!=t) {
            step.create(pw,ph,1,size_t(2),1,&lane.blobs);
            require(!step.empty());
            std::vector<vk_constant_type> params(4);
            params[0].i=pw; params[1].i=ph; params[2].i=step.cstep; params[3].f=t;
            cmd.record_pipeline(net.rife_v4_timestep,std::vector<VkMat>{step},params,step);
            lane.timestamp=t;
        }
        auto ex=lane.extractor(net);
        // A slight increase in occlusion confidence limits double outlines
        // at the corrected quarter steps. Midpoints use the original graph.
        riftMaskSlope=tracked && t!=0.5f ? 1.30f : 1.f;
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
    // A small ordered queue shared by one or two persistent WIC decoders.
    // The render thread alone owns Vulkan allocations and the output stream.
    struct Inputs {
        Job& job;
        const std::wstring& path;
        const int count;
        std::mutex guard;
        std::condition_variable changed;
        int claimed=0, consumed=0;
        bool stopping=false;
        Image ready[3];
        std::thread threads[2];

        Inputs(Job& job_,const std::wstring& path_,int n)
            : job(job_),path(path_),count(n) {
            const int workers=job.lookahead==3 ? 2 : job.lookahead;
            for(int i=0;i<workers;++i) {
                threads[i]=std::thread(&Inputs::decode,this);
            }
        }
        ~Inputs() {
            {
                std::lock_guard<std::mutex> lock(guard);
                stopping=true;
            }
            changed.notify_all();
            for(auto& thread:threads) if(thread.joinable()) thread.join();
        }
        void decode() {
            require(SUCCEEDED(CoInitializeEx(nullptr,COINIT_MULTITHREADED)));
            {
                // One factory per thread. Release all WIC objects before
                // uninitializing that thread's COM apartment.
                Com<IWICImagingFactory> local;
                require(SUCCEEDED(CoCreateInstance(CLSID_WICImagingFactory,nullptr,
                            CLSCTX_INPROC_SERVER,IID_PPV_ARGS(&local.ptr))));
                std::unique_lock<std::mutex> lock(guard);
                for(;;) {
                    changed.wait(lock,[&]{
                        return stopping || claimed==count || claimed-consumed<job.lookahead;
                    });
                    if (stopping || claimed==count) break;
                    int index=claimed++;
                    lock.unlock();
                    Image image=job.load(local.ptr,path,index);
                    lock.lock();
                    if (stopping) break;
                    // Slots stay reserved until consumed in index order,
                    // including when the second decoder finishes first.
                    ready[index%3]=std::move(image);
                    changed.notify_all();
                }
            }
            CoUninitialize();
        }
        Image take(IWICImagingFactory* factory) {
            if (!threads[0].joinable()) return job.load(factory,path,consumed++);
            std::unique_lock<std::mutex> lock(guard);
            changed.wait(lock,[&]{return stopping || ready[consumed%3];});
            Image frame=std::move(ready[consumed++%3]);
            lock.unlock();
            changed.notify_all();
            return frame;
        }
    };
    void run_cadence(IWICImagingFactory* factory,const std::wstring& path,int n,int target,const Bytes& holds) {
        const int factor=target/n;
        require(target==factor*n && (factor==2 || factor==4));
        const bool smooth=factor==4 && (holds[0]&2);
        Inputs input_frames(*this,path,n);
        auto cut=[&](int i){for(int s=1;s<factor;s++)if(holds[i*factor+s]&1)return true;return false;};
        auto ordinary=[&](Image a,Image b,int i){
            const bool same=a==b || *a->rgb==*b->rgb;
            if(same)b=a;
            int dx,dy;
            const bool tracked=smooth && !same && !cut(i) && i+1<n &&ink_motion(a->rgb->data(),b->rgb->data(),w,h,&dx,&dy)!=NO_TRACK;
            for(int k=0;k<factor;k++){
                float t=float(k)/factor;
                if(tracked)t+=0.20f*t*(1.f-t)*(1.f-2.f*t);
                output(a,b,same || (holds[i*factor+k]&1) ? 0.f : t,tracked);
            }
        };
        int i=0,read=0;
        Image next=input_frames.take(factory);read++;
        Image long_ref;
        while(i<n){
            std::vector<Image> group{next};
            Image following=read<n?input_frames.take(factory):Image{};if(following)read++;
            // The fifth repeated drawing is a deliberate long hold: never retime it.
            while(following && group.size()<5 && !cut(i+int(group.size())-1) && cadence_repeat(group[0]->rgb->data(),following->rgb->data(),w,h)){
                group.push_back(following);following=read<n?input_frames.take(factory):Image{};if(following)read++;
            }
            const int len=int(group.size());
            bool blocked=long_ref && cadence_repeat(long_ref->rgb->data(),group[0]->rgb->data(),w,h);
            if(!blocked)long_ref.reset();
            if(len>=5)long_ref=group[0];
            if(!blocked && len>1 && len<=4 && following && !cut(i+len-1)){
                for(int k=0;k<len*factor;k++)output(group[0],following,float(k)/(len*factor),false,k>0);
            }else{
                for(int k=0;k<len;k++)ordinary(group[k],k+1<len?group[k+1]:following?following:group[k],i+k);
            }
            i+=len;
            next=following;
        }
        require(read==n);
        while(!pending.empty())drain();
        if(writing.valid())writing.get();
        uint32_t summary[2]={0x52444631u,(uint32_t)predictions};send_data(summary,sizeof(summary));fflush(stdout);
    }
    void run(IWICImagingFactory* factory,const std::wstring& path,int n,int target,const Bytes& holds) {
        cadence=(holds[0]&4)!=0;
        if(cadence){run_cadence(factory,path,n,target,holds);return;}
        Inputs inputs(*this,path,n);
        Image left=inputs.take(factory);
        int j=0;
        const double scale=double(n)/target;
        // The first output is always the original. Bit 1 requests phase
        // correction for this job only, including with a warm worker.
        const bool smooth=target==4*n && (holds[0]&2);
        for(int i=0;i<n;++i) {
            Image right=i+1<n ? inputs.take(factory) : left;
            const bool same=(left==right || *left->rgb==*right->rgb);
            if(same) right=left;
            int dx,dy;
            const bool tracked=smooth && !same && !holds[4*i+1] && !holds[4*i+3]
                && ink_motion(left->rgb->data(),right->rgb->data(),w,h,&dx,&dy)!=NO_TRACK;
            while(j<target) {
                float position=float(j*scale);
                // Cut holds follow the rational output grid, even when float rounds up.
                bool next=holds[j] ? int64_t(j)*n>=int64_t(i+1)*target : position>=i+1;
                if(next && i+1<n) break;
                float t=position-i;
                // On tracked drawings RIFE can under-travel near each endpoint.
                // Adjust the network input symmetrically, keeping the source,
                // midpoint, presentation timestamps and duration unchanged.
                if(tracked) t+=0.20f*t*(1.f-t)*(1.f-2.f*t);
                output(left,right,same || holds[j] ? 0.f : t,tracked);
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
