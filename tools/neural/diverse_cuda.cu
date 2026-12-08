// One warp per market snapshot and pair of experts. The first 12 lanes
// of each half warp carry one expert's hidden layer, with both reflections.
#include <cuda_runtime.h>
#include <chrono>
#include <cstdio>
#include <cstdlib>
#include <fstream>
#include <vector>

constexpr int width=1440, frames=512;
__constant__ float mean[48], deviation[48];

static void check(cudaError_t err) {
    if(err!=cudaSuccess) {
        std::fprintf(stderr,"%s\n",cudaGetErrorString(err));
        std::exit(1);
    }
}
__global__ void forecast(const float *x, const float *w, float *result) {
    const int id=blockIdx.x*blockDim.x+threadIdx.x;
    const int frame=id/(16*120), expert=id/16%120, lane=id%16;
    const int k=expert*12+lane;
    const float *input=x+48*frame;
    float d=0, vol=0;
    if(lane<12){
        float a=w[48*width+k], b=a;
        #pragma unroll
        for(int j=0;j<48;j++){
            const int r=j%16;
            const int src=(r==1||r==14)?j+1:(r==2||r==15)?j-1:j;
            const float sign=(r==1||r==2||r==5||r==7||r==9)?1.f:-1.f;
            const float z=(input[j]-mean[j])/deviation[j];
            const float m=(input[src]*sign-mean[j])/deviation[j];
            a+=w[j*width+k]*fminf(5.f,fmaxf(-5.f,z));
            b+=w[j*width+k]*fminf(5.f,fmaxf(-5.f,m));
        }
        a=tanhf(a);b=tanhf(b);
        d=(a-b)*w[49*width+k];
        vol=(a+b)*w[50*width+k];
    }
    for(int delta=8;delta>0;delta/=2){
        d+=__shfl_down_sync(0xffffffff,d,delta,16);
        vol+=__shfl_down_sync(0xffffffff,vol,delta,16);
    }
    if(lane==0){
        result[2*(id/16)]=.5f*d*w[51*width+120+expert];
        result[2*(id/16)+1]=.5f*vol+w[51*width+expert];
    }
}
static void load(const char *file,float *data,size_t bytes){
    std::ifstream f(file,std::ios::binary);
    if(!f.read(reinterpret_cast<char*>(data),bytes)||f.peek()!=EOF)std::exit(2);
}
int main(int argc,char **argv){
    if(argc!=5)return 1;
    float *x,*y,*dx,*dy,*dw;
    constexpr size_t in=48*sizeof(float),out=240*sizeof(float);
    float norm[96];load(argv[1],norm,sizeof(norm));
    check(cudaMemcpyToSymbol(mean,norm,in));
    check(cudaMemcpyToSymbol(deviation,norm+48,in));
    std::vector<float> weights(51*width+240);
    const size_t bytes=weights.size()*sizeof(float);
    load(argv[2],weights.data(),bytes);
    check(cudaMalloc(&dw,bytes));
    check(cudaMemcpy(dw,weights.data(),bytes,cudaMemcpyHostToDevice));
    check(cudaMallocHost(&x,frames*in));check(cudaMallocHost(&y,frames*out));
    check(cudaMalloc(&dx,frames*in));check(cudaMalloc(&dy,frames*out));
    load(argv[3],x,frames*in);
    cudaStream_t stream;
    check(cudaStreamCreateWithFlags(&stream,cudaStreamNonBlocking));
    for(int n:{1,5,32,128,frames}){
        cudaGraph_t graph;
        cudaGraphExec_t exec;
        check(cudaStreamBeginCapture(stream,cudaStreamCaptureModeGlobal));
        check(cudaMemcpyAsync(dx,x,n*in,cudaMemcpyHostToDevice,stream));
        forecast<<<15*n,128,0,stream>>>(dx,dw,dy);
        check(cudaMemcpyAsync(y,dy,n*out,cudaMemcpyDeviceToHost,stream));
        check(cudaStreamEndCapture(stream,&graph));
        check(cudaGraphInstantiate(&exec,graph,0));
        auto run=[&](){
            check(cudaGraphLaunch(exec,stream));check(cudaStreamSynchronize(stream));
        };
        for(int j=0;j<16;j++)run();
        for(int r=0;r<3;r++){
            auto start=std::chrono::steady_clock::now();
            for(int j=0;j<128;j++)run();
            auto elapsed=std::chrono::steady_clock::now()-start;
            std::printf("%d %.6f\n",n,std::chrono::duration<double,std::micro>(elapsed).count()/128);
        }
        check(cudaGraphExecDestroy(exec));check(cudaGraphDestroy(graph));
    }
    std::ofstream f(argv[4],std::ios::binary);
    f.write(reinterpret_cast<char*>(y),frames*out);
    check(cudaStreamDestroy(stream));check(cudaFree(dx));check(cudaFree(dy));check(cudaFree(dw));
    check(cudaFreeHost(x));check(cudaFreeHost(y));
    return f?0:3;
}
