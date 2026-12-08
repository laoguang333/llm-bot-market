// Offline batch inference for independent v5 decisions. Input records are
// [owner_index, x0..x9] float32. Each output is [sell, hold, buy].
#include <cuda_runtime.h>
#include <chrono>
#include <cstdio>
#include <cstdlib>
#include <fstream>

static void check(cudaError_t code) {
    if (code != cudaSuccess) {
        std::fprintf(stderr, "%s\n", cudaGetErrorString(code));
        std::exit(1);
    }
}
__global__ void policy(const float *weights, const float *input, float *out, int n) {
    int i = blockIdx.x * blockDim.x + threadIdx.x;
    if (i >= n) return;
    const float *x = input + 11 * i;
    const float *w = weights + int(x[0]) * 30;
    float a = 0, b = 0, c = 0;
    #pragma unroll
    for (int j = 0; j < 10; j++) {
        a += x[1+j] * w[3*j];
        b += x[1+j] * w[3*j+1];
        c += x[1+j] * w[3*j+2];
    }
    float peak = fmaxf(a, fmaxf(b,c));
    a = expf(a-peak); b = expf(b-peak); c = expf(c-peak);
    float z = a+b+c;
    out[3*i] = a/z; out[3*i+1] = b/z; out[3*i+2] = c/z;
}
static void load(const char *file, float *buf, size_t bytes) {
    std::ifstream f(file, std::ios::binary);
    if (!f.read(reinterpret_cast<char*>(buf), bytes) || f.peek() != EOF) std::exit(2);
}
int main(int argc, char **argv) {
    if (argc != 4) return 1;
    constexpr int count = 32768, width = 4000*30;
    float *in, *out, *di, *dout, *dw;
    check(cudaMallocHost(&in, count*11*sizeof(float)));
    check(cudaMallocHost(&out, count*3*sizeof(float)));
    check(cudaMalloc(&di, count*11*sizeof(float)));
    check(cudaMalloc(&dout, count*3*sizeof(float)));
    check(cudaMalloc(&dw, width*sizeof(float)));
    float *weights = new float[width];
    load(argv[1], weights, width*sizeof(float));
    load(argv[2], in, count*11*sizeof(float));
    for (int i=0; i<count; i++) if (!(in[i*11]>=0 && in[i*11]<4000)) return 3;
    check(cudaMemcpy(dw, weights, width*sizeof(float), cudaMemcpyHostToDevice));
    delete[] weights;
    cudaEvent_t start, stop;
    check(cudaEventCreate(&start)); check(cudaEventCreate(&stop));
    cudaStream_t stream;
    check(cudaStreamCreateWithFlags(&stream,cudaStreamNonBlocking));
    for (int n : {1,32,256,1024,4096,8192,count}) {
        auto kernel = [&]() { policy<<<(n+127)/128,128>>>(dw,di,dout,n); };
        auto roundtrip = [&]() {
            check(cudaMemcpyAsync(di,in,n*11*sizeof(float),cudaMemcpyHostToDevice));
            kernel();
            check(cudaMemcpyAsync(out,dout,n*3*sizeof(float),cudaMemcpyDeviceToHost));
            check(cudaStreamSynchronize(nullptr));
        };
        for (int i=0;i<16;i++) roundtrip();
        constexpr int reps=256;
        // Replay one full host-to-device / kernel / device-to-host sequence.
        cudaGraph_t graph;
        cudaGraphExec_t exec;
        check(cudaStreamBeginCapture(stream,cudaStreamCaptureModeGlobal));
        check(cudaMemcpyAsync(di,in,n*11*sizeof(float),cudaMemcpyHostToDevice,stream));
        policy<<<(n+127)/128,128,0,stream>>>(dw,di,dout,n);
        check(cudaMemcpyAsync(out,dout,n*3*sizeof(float),cudaMemcpyDeviceToHost,stream));
        check(cudaStreamEndCapture(stream,&graph));
        check(cudaGraphInstantiate(&exec,graph,0));
        auto replay = [&]() {
            check(cudaGraphLaunch(exec,stream));
            check(cudaStreamSynchronize(stream));
        };
        for (int i=0;i<16;i++) replay();
        for (int t=0;t<3;t++) {
            check(cudaEventRecord(start));
            for (int i=0;i<reps;i++) kernel();
            check(cudaEventRecord(stop));
            check(cudaEventSynchronize(stop));
            float ms;
            check(cudaEventElapsedTime(&ms,start,stop));
            auto begin=std::chrono::steady_clock::now();
            for (int i=0;i<reps;i++) roundtrip();
            double us=std::chrono::duration<double,std::micro>(std::chrono::steady_clock::now()-begin).count();
            begin=std::chrono::steady_clock::now();
            for (int i=0;i<reps;i++) replay();
            double graph_us=std::chrono::duration<double,std::micro>(std::chrono::steady_clock::now()-begin).count();
            std::printf("%d %.6f %.6f %.6f\n",n,ms*1000/reps,us/reps,graph_us/reps);
        }
        check(cudaGraphExecDestroy(exec)); check(cudaGraphDestroy(graph));
    }
    check(cudaStreamDestroy(stream));
    std::ofstream f(argv[3],std::ios::binary);
    f.write(reinterpret_cast<char*>(out),count*3*sizeof(float));
    check(cudaEventDestroy(start)); check(cudaEventDestroy(stop));
    check(cudaFree(di)); check(cudaFree(dout)); check(cudaFree(dw));
    check(cudaFreeHost(in)); check(cudaFreeHost(out));
    return f ? 0 : 4;
}
