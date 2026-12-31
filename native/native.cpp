// x64 MSVC native copy + MD5 worker. The host supplies all full paths.
// Each existing source is read-only. New output files are created exclusively.
using D = unsigned long;
using U = unsigned int;
using B = unsigned char;
using H = void*;
using Size = unsigned long long;
struct Stamp { D lo, hi; };
struct FileInfo {
    D attributes;
    Stamp created, accessed, written;
    D volume, high, low, links, indexHi, indexLo;
};
static_assert(sizeof(FileInfo)==52);
using Worker = D (__stdcall *)(void*);
#define API extern "C" __declspec(dllimport)
API H __stdcall CreateFileW(const wchar_t*, D, D, void*, D, D, H);
API int __stdcall CloseHandle(H);
API int __stdcall GetFileInformationByHandle(H,FileInfo*);
API int __stdcall SetFileTime(H,const Stamp*,const Stamp*,const Stamp*);
API int __stdcall SetFileAttributesW(const wchar_t*,D);
API int __stdcall CreateDirectoryW(const wchar_t*,void*);
API int __stdcall ReadFile(H,void*,D,D*,void*);
API int __stdcall WriteFile(H,const void*,D,D*,void*);
API D __stdcall GetLastError();
API H __stdcall GetProcessHeap();
API H __stdcall HeapAlloc(H,D,Size);
API int __stdcall HeapFree(H,D,H);
API H __stdcall CreateThread(void*,Size,Worker,void*,D,D*);
API D __stdcall WaitForSingleObject(H,D);
API int __stdcall GetExitCodeThread(H,D*);
API long __stdcall BCryptOpenAlgorithmProvider(H*,const wchar_t*,const wchar_t*,D);
API long __stdcall BCryptCloseAlgorithmProvider(H,D);
API long __stdcall BCryptCreateHash(H,H*,B*,D,B*,D,D);
API long __stdcall BCryptHashData(H,B*,D,D);
API long __stdcall BCryptFinishHash(H,B*,D,D);
API long __stdcall BCryptDestroyHash(H);
extern "C" long _InterlockedIncrement(volatile long*);
extern "C" long long _InterlockedExchangeAdd64(volatile long long*,long long);
#pragma intrinsic(_InterlockedIncrement)
#pragma intrinsic(_InterlockedExchangeAdd64)
extern "C" void __cdecl __security_init_cookie();
extern "C" int __stdcall NativeInit(H,D reason,void*) {
    if (reason==1) __security_init_cookie();
    return 1;
}

struct Job {
    const wchar_t* src;
    const wchar_t* dst;
    Size size;
    B digest[16];
    D error;
};
static_assert(sizeof(Job)==48);
struct Progress {
    volatile long long bytes;
    volatile long completed;
    volatile long cancelled;
};
struct Batch {
    Job* jobs;
    U count, chunk, flags;
    H md5;
    volatile long next;
    Progress* progress;
};
struct File {
    H handle;
    ~File() { if (handle!=(H)(Size)-1) CloseHandle(handle); }
    bool valid() const { return handle!=(H)(Size)-1; }
};
// Create missing parents inside the temporary package, not the source directory.
D ensure_parent(wchar_t* path,Size end) {
    while(end && path[end-1]!=L'\\' && path[end-1]!=L'/') --end;
    if(end<=3) return 3;
    wchar_t sep=path[end-1];
    path[end-1]=0;
    D status=CreateDirectoryW(path,nullptr)?0:GetLastError();
    if(status==3) {
        status=ensure_parent(path,end-1);
        if(!status) status=CreateDirectoryW(path,nullptr)?0:GetLastError();
    }
    path[end-1]=sep;
    return status==183 ? 0:status;
}
D make_folder(const wchar_t* target) {
    Size n=0;
    while(target[n]) ++n;
    if(n>=32767) return 206;
    H heap=GetProcessHeap();
    auto path=static_cast<wchar_t*>(HeapAlloc(heap,0,(n+1)*sizeof(wchar_t)));
    if(!path) return 8;
    for(Size i=0;i<=n;++i) path[i]=target[i];
    D status=ensure_parent(path,n);
    HeapFree(heap,0,path);
    return status;
}
D transfer(Job& job,H hash,B* buffer,D capacity,U flags,Progress* progress) {
    const D sequential = 0x08000000;
    File in{CreateFileW(job.src,0x80000000u,7,nullptr,3,(flags&1)?sequential:0,nullptr)};
    if(!in.valid()) return GetLastError();
    FileInfo info;
    if(!GetFileInformationByHandle(in.handle,&info)) return GetLastError();
    Size remaining = (Size(info.high)<<32) | info.low;
    if(job.size!=remaining) return 1006;  // changed since enumeration
    {
        File out{job.dst ? CreateFileW(job.dst,0x40000000u,0,nullptr,1,(flags&2)?sequential:0,nullptr) : (H)(Size)-1};
        if(job.dst && !out.valid() && (flags&8) && GetLastError()==3) {
            D rc=make_folder(job.dst);
            if(rc) return rc;
            out.handle=CreateFileW(job.dst,0x40000000u,0,nullptr,1,(flags&2)?sequential:0,nullptr);
        }
        if(job.dst && !out.valid()) return GetLastError();
        while(remaining) {
            if(progress->cancelled) return 1223;
            D n=0, written=0, want=remaining>capacity ? capacity : (D)remaining;
            if(!ReadFile(in.handle,buffer,want,&n,nullptr)) return GetLastError();
            if(!n) return 38;
            long code=BCryptHashData(hash,buffer,n,0);
            if(code<0) return (D)code;
            if(job.dst) {
                if(!WriteFile(out.handle,buffer,n,&written,nullptr)) return GetLastError();
                if(written!=n) return 29;
            }
            _InterlockedExchangeAdd64(&progress->bytes,n);
            remaining-=n;
        }
        long code=BCryptFinishHash(hash,job.digest,16,0);
        if(code<0) return (D)code;
        FileInfo after;
        if(!GetFileInformationByHandle(in.handle,&after)) return GetLastError();
        if(after.high!=info.high || after.low!=info.low || after.written.lo!=info.written.lo ||
           after.written.hi!=info.written.hi) return 1006;
        if(job.dst && !SetFileTime(out.handle,nullptr,&info.accessed,&info.written)) return GetLastError();
    }
    if(job.dst && (info.attributes&1) && !SetFileAttributesW(job.dst,1)) return GetLastError();
    return 0;
}
D __stdcall process(void* arg) {
    auto& batch=*static_cast<Batch*>(arg);
    H heap=GetProcessHeap();
    B* buf=static_cast<B*>(HeapAlloc(heap,0,batch.chunk));
    if(!buf) return 8;
    H hash=nullptr;
    D error=(D)BCryptCreateHash(batch.md5,&hash,nullptr,0,nullptr,0,0x20);
    if(!error) {
        while(!batch.progress->cancelled) {
            U i=(U)_InterlockedIncrement(&batch.next);
            if(i>=batch.count) break;
            Job& job = batch.jobs[i];
            error=transfer(job,hash,buf,batch.chunk,batch.flags,batch.progress);
            job.error=error;
            if(error) break;
            _InterlockedIncrement(&batch.progress->completed);
        }
        BCryptDestroyHash(hash);
    }
    HeapFree(heap,0,buf);
    return error;
}
extern "C" __declspec(dllexport) U copy_and_hash(Job* jobs,U count,U workers,U chunk,U flags,Progress* progress) {
    if(!jobs || !progress || !workers || workers>64 || !chunk || chunk>16777216u) return 87;
    Batch batch{jobs,count,chunk,flags,nullptr,-1,progress};
    D status=(D)BCryptOpenAlgorithmProvider(&batch.md5,L"MD5",nullptr,0);
    if(status) return status;
    H heap=GetProcessHeap();
    H* pool=static_cast<H*>(HeapAlloc(heap,0,sizeof(H)*workers));
    if(!pool) { BCryptCloseAlgorithmProvider(batch.md5,0); return 8; }
    U active=0;
    for(;active<workers;++active) {
        pool[active]=CreateThread(nullptr,0,process,&batch,0,nullptr);
        if(!pool[active]) {status=GetLastError();break;}
    }
    for(U i=0;i<active;++i) {
        WaitForSingleObject(pool[i],0xffffffffu);
        D result=0;
        if(!GetExitCodeThread(pool[i],&result)) status=GetLastError();
        if(result) status=result;
        CloseHandle(pool[i]);
    }
    HeapFree(heap,0,pool);
    BCryptCloseAlgorithmProvider(batch.md5,0);
    return status;
}
