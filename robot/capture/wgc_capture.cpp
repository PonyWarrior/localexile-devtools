// wgc_capture.cpp - Standalone per-HWND Windows Graphics Capture helper.
// Pipes raw BGRA frames to stdout (binary) and emits "SIZE W H\n" on stderr before the first frame.
// Supports optional per-PID WASAPI process loopback audio capture via --audio-out <path.wav>.
// Exits cleanly on stdin EOF, Ctrl+C, --max-seconds, or target HWND destruction.

#define WIN32_LEAN_AND_MEAN
#define NOMINMAX
#include <windows.h>
#include <audioclient.h>
#include <audioclientactivationparams.h>
#include <d3d11.h>
#include <dxgi1_2.h>
#include <fcntl.h>
#include <io.h>
#include <mmdeviceapi.h>
#include <objbase.h>
#include <roapi.h>
#include <windows.graphics.capture.interop.h>
#include <windows.graphics.directx.direct3d11.interop.h>
#include <wrl/implements.h>

#include <winrt/Windows.Foundation.h>
#include <winrt/Windows.Graphics.h>
#include <winrt/Windows.Graphics.Capture.h>
#include <winrt/Windows.Graphics.DirectX.h>
#include <winrt/Windows.Graphics.DirectX.Direct3D11.h>

#include <atomic>
#include <chrono>
#include <cmath>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <mutex>
#include <string>
#include <thread>
#include <vector>

using namespace winrt;
using namespace winrt::Windows::Graphics;
using namespace winrt::Windows::Graphics::Capture;
using namespace winrt::Windows::Graphics::DirectX;
using namespace winrt::Windows::Graphics::DirectX::Direct3D11;

namespace {

std::atomic<bool> g_stop{false};
std::atomic<bool> g_closed{false};

BOOL WINAPI console_ctrl_handler(DWORD ctrl_type) {
    switch (ctrl_type) {
    case CTRL_C_EVENT:
    case CTRL_BREAK_EVENT:
    case CTRL_CLOSE_EVENT:
    case CTRL_SHUTDOWN_EVENT:
        g_stop.store(true, std::memory_order_release);
        return TRUE;
    default:
        return FALSE;
    }
}

struct Options {
    HWND hwnd = nullptr;
    int fps = 24;
    double max_seconds = 60.0;
    std::string timestamps_path;
    std::string out_size_path;
    std::string audio_out_path;
    DWORD pid = 0;
    bool cursor = false;
};

bool parse_hwnd(const char* s, HWND& out) {
    if (!s || !*s) return false;
    char* end = nullptr;
    unsigned long long val = std::strtoull(s, &end, 0);
    if (end == s || *end != '\0' || val == 0) return false;
    out = reinterpret_cast<HWND>(static_cast<uintptr_t>(val));
    return true;
}

bool parse_args(int argc, char** argv, Options& opt) {
    for (int i = 1; i < argc; ++i) {
        std::string a = argv[i];
        auto next = [&](const char* flag) -> const char* {
            if (i + 1 >= argc) {
                std::fprintf(stderr, "ERROR missing value for %s\n", flag);
                return nullptr;
            }
            return argv[++i];
        };
        if (a == "--hwnd") {
            const char* v = next("--hwnd");
            if (!v || !parse_hwnd(v, opt.hwnd)) {
                std::fprintf(stderr, "ERROR invalid --hwnd value\n");
                return false;
            }
        } else if (a == "--fps") {
            const char* v = next("--fps");
            if (!v) return false;
            opt.fps = std::atoi(v);
            if (opt.fps < 1 || opt.fps > 60) {
                std::fprintf(stderr, "ERROR --fps must be in 1..60\n");
                return false;
            }
        } else if (a == "--max-seconds") {
            const char* v = next("--max-seconds");
            if (!v) return false;
            opt.max_seconds = std::atof(v);
            if (!std::isfinite(opt.max_seconds) || opt.max_seconds <= 0.0) {
                std::fprintf(stderr, "ERROR --max-seconds must be finite and > 0\n");
                return false;
            }
        } else if (a == "--timestamps") {
            const char* v = next("--timestamps");
            if (!v) return false;
            opt.timestamps_path = v;
        } else if (a == "--out-size") {
            const char* v = next("--out-size");
            if (!v) return false;
            opt.out_size_path = v;
        } else if (a == "--audio-out") {
            const char* v = next("--audio-out");
            if (!v) return false;
            opt.audio_out_path = v;
        } else if (a == "--pid") {
            const char* v = next("--pid");
            if (!v) return false;
            char* end = nullptr;
            unsigned long val = std::strtoul(v, &end, 0);
            if (end == v || *end != '\0' || val == 0) {
                std::fprintf(stderr, "ERROR invalid --pid value\n");
                return false;
            }
            opt.pid = static_cast<DWORD>(val);
        } else if (a == "--cursor") {
            opt.cursor = true;
        } else if (a == "--help" || a == "-h") {
            std::fprintf(stderr,
                "usage: wgc_capture --hwnd <dec|hex> [--fps 1..60] [--max-seconds F] "
                "[--timestamps path] [--out-size path] [--audio-out path.wav] [--pid N] [--cursor]\n");
            return false;
        } else {
            std::fprintf(stderr, "ERROR unknown arg: %s\n", a.c_str());
            return false;
        }
    }
    if (!opt.hwnd) {
        std::fprintf(stderr, "ERROR --hwnd is required\n");
        return false;
    }
    return true;
}

std::string utc_now_iso_ms() {
    SYSTEMTIME st{};
    GetSystemTime(&st);
    char buf[64];
    std::snprintf(buf, sizeof(buf), "%04u-%02u-%02uT%02u:%02u:%02u.%03uZ",
                  st.wYear, st.wMonth, st.wDay,
                  st.wHour, st.wMinute, st.wSecond, st.wMilliseconds);
    return buf;
}

bool write_all(FILE* f, const uint8_t* data, size_t size) {
    size_t sent = 0;
    while (sent < size) {
        size_t n = std::fwrite(data + sent, 1, size - sent, f);
        if (n == 0) return false;
        sent += n;
    }
    return true;
}

#pragma pack(push, 1)
struct WavHeader {
    char riff[4];
    uint32_t riff_size;
    char wave[4];
    char fmt[4];
    uint32_t fmt_size;
    uint16_t audio_format;
    uint16_t num_channels;
    uint32_t sample_rate;
    uint32_t byte_rate;
    uint16_t block_align;
    uint16_t bits_per_sample;
    char data[4];
    uint32_t data_size;
};
#pragma pack(pop)

static_assert(sizeof(WavHeader) == 44, "WAV header must be 44 bytes");

WavHeader make_wav_header(uint32_t sample_rate, uint16_t channels, uint16_t bits, uint32_t data_bytes) {
    WavHeader h{};
    std::memcpy(h.riff, "RIFF", 4);
    h.riff_size = 36u + data_bytes;
    std::memcpy(h.wave, "WAVE", 4);
    std::memcpy(h.fmt, "fmt ", 4);
    h.fmt_size = 16u;
    h.audio_format = 1u; // WAVE_FORMAT_PCM
    h.num_channels = channels;
    h.sample_rate = sample_rate;
    h.block_align = static_cast<uint16_t>(channels * (bits / 8));
    h.byte_rate = sample_rate * h.block_align;
    h.bits_per_sample = bits;
    std::memcpy(h.data, "data", 4);
    h.data_size = data_bytes;
    return h;
}

class ProcessLoopbackCompletionHandler final
    : public Microsoft::WRL::RuntimeClass<
          Microsoft::WRL::RuntimeClassFlags<Microsoft::WRL::ClassicCom>,
          Microsoft::WRL::FtmBase,
          IActivateAudioInterfaceCompletionHandler> {
public:
    ProcessLoopbackCompletionHandler() : event_(CreateEventW(nullptr, FALSE, FALSE, nullptr)) {}
    ~ProcessLoopbackCompletionHandler() override {
        if (event_) CloseHandle(event_);
    }

    STDMETHODIMP ActivateCompleted(IActivateAudioInterfaceAsyncOperation* op) override {
        if (op) {
            op->GetActivateResult(&activate_hr_, &activated_interface_);
        } else {
            activate_hr_ = E_POINTER;
        }
        if (event_) SetEvent(event_);
        return S_OK;
    }

    HANDLE event() const { return event_; }
    HRESULT activate_hr() const { return activate_hr_; }
    IUnknown* activated_interface() const { return activated_interface_.Get(); }

private:
    HANDLE event_ = nullptr;
    HRESULT activate_hr_ = E_FAIL;
    Microsoft::WRL::ComPtr<IUnknown> activated_interface_;
};

void run_process_loopback_capture(DWORD target_pid, const std::string& wav_path, double max_seconds) {
    constexpr uint32_t kSampleRate = 48000;
    constexpr uint16_t kChannels = 2;
    constexpr uint16_t kBits = 16;
    constexpr uint16_t kBlockAlign = kChannels * (kBits / 8);

    HRESULT com_hr = CoInitializeEx(nullptr, COINIT_MULTITHREADED);
    const bool com_uninit = SUCCEEDED(com_hr);

    FILE* wav = std::fopen(wav_path.c_str(), "wb");
    if (!wav) {
        std::fprintf(stderr, "AUDIO_ERROR cannot open wav file: %s\n", wav_path.c_str());
        std::fflush(stderr);
        if (com_uninit) CoUninitialize();
        return;
    }

    WavHeader hdr = make_wav_header(kSampleRate, kChannels, kBits, 0);
    std::fwrite(&hdr, 1, sizeof(hdr), wav);

    uint64_t total_frames = 0;
    HANDLE sample_event = nullptr;
    IAudioClient* audio_client = nullptr;
    IAudioCaptureClient* capture_client = nullptr;
    bool started = false;

    do {
        AUDIOCLIENT_ACTIVATION_PARAMS params{};
        params.ActivationType = AUDIOCLIENT_ACTIVATION_TYPE_PROCESS_LOOPBACK;
        params.ProcessLoopbackParams.TargetProcessId = target_pid;
        params.ProcessLoopbackParams.ProcessLoopbackMode = PROCESS_LOOPBACK_MODE_INCLUDE_TARGET_PROCESS_TREE;

        PROPVARIANT activate_params{};
        PropVariantInit(&activate_params);
        activate_params.vt = VT_BLOB;
        activate_params.blob.cbSize = sizeof(params);
        activate_params.blob.pBlobData = reinterpret_cast<BYTE*>(&params);

        auto handler = Microsoft::WRL::Make<ProcessLoopbackCompletionHandler>();
        if (!handler || !handler->event()) {
            std::fprintf(stderr, "AUDIO_ERROR failed to create completion handler\n");
            break;
        }

        Microsoft::WRL::ComPtr<IActivateAudioInterfaceAsyncOperation> async_op;
        HRESULT hr = ActivateAudioInterfaceAsync(
            VIRTUAL_AUDIO_DEVICE_PROCESS_LOOPBACK,
            __uuidof(IAudioClient),
            &activate_params,
            handler.Get(),
            &async_op);
        if (FAILED(hr)) {
            std::fprintf(stderr, "AUDIO_ERROR ActivateAudioInterfaceAsync failed hr=0x%08x\n", static_cast<unsigned>(hr));
            break;
        }

        DWORD wr = WaitForSingleObject(handler->event(), 5000);
        if (wr != WAIT_OBJECT_0) {
            std::fprintf(stderr, "AUDIO_ERROR ActivateAudioInterfaceAsync timed out\n");
            break;
        }
        if (FAILED(handler->activate_hr()) || !handler->activated_interface()) {
            std::fprintf(stderr, "AUDIO_ERROR GetActivateResult failed hr=0x%08x\n", static_cast<unsigned>(handler->activate_hr()));
            break;
        }

        hr = handler->activated_interface()->QueryInterface(__uuidof(IAudioClient), reinterpret_cast<void**>(&audio_client));
        if (FAILED(hr) || !audio_client) {
            std::fprintf(stderr, "AUDIO_ERROR QI IAudioClient failed hr=0x%08x\n", static_cast<unsigned>(hr));
            break;
        }

        WAVEFORMATEX wfx{};
        wfx.wFormatTag = WAVE_FORMAT_PCM;
        wfx.nChannels = kChannels;
        wfx.nSamplesPerSec = kSampleRate;
        wfx.wBitsPerSample = kBits;
        wfx.nBlockAlign = kBlockAlign;
        wfx.nAvgBytesPerSec = kSampleRate * kBlockAlign;
        wfx.cbSize = 0;

        constexpr DWORD kFlags =
            AUDCLNT_STREAMFLAGS_LOOPBACK |
            AUDCLNT_STREAMFLAGS_EVENTCALLBACK |
            AUDCLNT_STREAMFLAGS_AUTOCONVERTPCM |
            AUDCLNT_STREAMFLAGS_SRC_DEFAULT_QUALITY;
        constexpr REFERENCE_TIME kBufferDuration100ns = 2000000; // 200 ms

        hr = audio_client->Initialize(AUDCLNT_SHAREMODE_SHARED, kFlags, kBufferDuration100ns, 0, &wfx, nullptr);
        if (FAILED(hr)) {
            std::fprintf(stderr, "AUDIO_ERROR IAudioClient::Initialize failed hr=0x%08x\n", static_cast<unsigned>(hr));
            break;
        }

        sample_event = CreateEventW(nullptr, FALSE, FALSE, nullptr);
        if (!sample_event) {
            std::fprintf(stderr, "AUDIO_ERROR CreateEvent failed\n");
            break;
        }

        hr = audio_client->SetEventHandle(sample_event);
        if (FAILED(hr)) {
            std::fprintf(stderr, "AUDIO_ERROR SetEventHandle failed hr=0x%08x\n", static_cast<unsigned>(hr));
            break;
        }

        hr = audio_client->GetService(__uuidof(IAudioCaptureClient), reinterpret_cast<void**>(&capture_client));
        if (FAILED(hr) || !capture_client) {
            std::fprintf(stderr, "AUDIO_ERROR GetService(IAudioCaptureClient) failed hr=0x%08x\n", static_cast<unsigned>(hr));
            break;
        }

        hr = audio_client->Start();
        if (FAILED(hr)) {
            std::fprintf(stderr, "AUDIO_ERROR IAudioClient::Start failed hr=0x%08x\n", static_cast<unsigned>(hr));
            break;
        }
        started = true;

        std::fprintf(stderr, "AUDIO_READY %u %u %u %lu\n",
                     kSampleRate, static_cast<unsigned>(kChannels), static_cast<unsigned>(kBits),
                     static_cast<unsigned long>(target_pid));
        std::fflush(stderr);

        std::vector<uint8_t> silence_buf(4096 * kBlockAlign, 0);
        const auto t_start = std::chrono::steady_clock::now();

        auto write_silence = [&](uint64_t frames) {
            while (frames > 0) {
                uint64_t chunk = std::min<uint64_t>(frames, silence_buf.size() / kBlockAlign);
                std::fwrite(silence_buf.data(), 1, static_cast<size_t>(chunk) * kBlockAlign, wav);
                total_frames += chunk;
                frames -= chunk;
            }
        };

        while (!g_stop.load(std::memory_order_acquire) && !g_closed.load(std::memory_order_acquire)) {
            double elapsed_s = std::chrono::duration<double>(std::chrono::steady_clock::now() - t_start).count();
            if (elapsed_s >= max_seconds + 0.25) {
                break;
            }

            WaitForSingleObject(sample_event, 25);

            UINT32 packet_len = 0;
            while (SUCCEEDED(capture_client->GetNextPacketSize(&packet_len)) && packet_len > 0) {
                BYTE* data = nullptr;
                UINT32 num_frames = 0;
                DWORD flags = 0;
                hr = capture_client->GetBuffer(&data, &num_frames, &flags, nullptr, nullptr);
                if (FAILED(hr)) break;

                if (num_frames > 0) {
                    if ((flags & AUDCLNT_BUFFERFLAGS_SILENT) || !data) {
                        write_silence(num_frames);
                    } else {
                        std::fwrite(data, 1, static_cast<size_t>(num_frames) * kBlockAlign, wav);
                        total_frames += num_frames;
                    }
                }
                capture_client->ReleaseBuffer(num_frames);
                if (g_stop.load(std::memory_order_acquire)) break;
            }

            // Keep WAV timeline aligned with wall-clock time during completely quiet periods.
            elapsed_s = std::chrono::duration<double>(std::chrono::steady_clock::now() - t_start).count();
            const uint64_t target_frames = static_cast<uint64_t>(elapsed_s * static_cast<double>(kSampleRate));
            if (target_frames > total_frames + (kSampleRate / 20)) {
                write_silence(target_frames - total_frames);
            }
        }
    } while (false);

    if (started && audio_client) audio_client->Stop();
    if (capture_client) capture_client->Release();
    if (audio_client) audio_client->Release();
    if (sample_event) CloseHandle(sample_event);

    const uint64_t data_bytes_u64 = total_frames * kBlockAlign;
    const uint32_t data_bytes = (data_bytes_u64 > 0xFFFF0000ULL) ? 0xFFFF0000u : static_cast<uint32_t>(data_bytes_u64);
    hdr = make_wav_header(kSampleRate, kChannels, kBits, data_bytes);
    std::fseek(wav, 0, SEEK_SET);
    std::fwrite(&hdr, 1, sizeof(hdr), wav);
    std::fflush(wav);
    std::fclose(wav);

    std::fprintf(stderr, "AUDIO_FRAMES %llu\n", static_cast<unsigned long long>(total_frames));
    std::fflush(stderr);

    if (com_uninit) CoUninitialize();
}

IDirect3DDevice create_d3d_device(com_ptr<ID3D11Device>& d3d_dev, com_ptr<ID3D11DeviceContext>& d3d_ctx) {
    UINT flags = D3D11_CREATE_DEVICE_BGRA_SUPPORT;
    D3D_FEATURE_LEVEL fl{};
    HRESULT hr = D3D11CreateDevice(
        nullptr, D3D_DRIVER_TYPE_HARDWARE, nullptr, flags,
        nullptr, 0, D3D11_SDK_VERSION,
        d3d_dev.put(), &fl, d3d_ctx.put());
    if (FAILED(hr)) {
        hr = D3D11CreateDevice(
            nullptr, D3D_DRIVER_TYPE_WARP, nullptr, flags,
            nullptr, 0, D3D11_SDK_VERSION,
            d3d_dev.put(), &fl, d3d_ctx.put());
    }
    check_hresult(hr);

    com_ptr<IDXGIDevice> dxgi_dev = d3d_dev.as<IDXGIDevice>();
    com_ptr<::IInspectable> inspectable;
    check_hresult(CreateDirect3D11DeviceFromDXGIDevice(dxgi_dev.get(), inspectable.put()));
    return inspectable.as<IDirect3DDevice>();
}

GraphicsCaptureItem create_item_for_hwnd(HWND hwnd) {
    auto factory = get_activation_factory<GraphicsCaptureItem, ::IGraphicsCaptureItemInterop>();
    GraphicsCaptureItem item{nullptr};
    check_hresult(factory->CreateForWindow(
        hwnd, guid_of<ABI::Windows::Graphics::Capture::IGraphicsCaptureItem>(), put_abi(item)));
    return item;
}

} // namespace

int main(int argc, char** argv) {
    Options opt;
    if (!parse_args(argc, argv, opt)) {
        return 1;
    }

    if (!IsWindow(opt.hwnd)) {
        std::fprintf(stderr, "ERROR invalid HWND %p\n", opt.hwnd);
        return 2;
    }

    // Binary unbuffered stdout for raw BGRA frames.
    _setmode(_fileno(stdout), _O_BINARY);
    std::setvbuf(stdout, nullptr, _IONBF, 0);

    SetConsoleCtrlHandler(console_ctrl_handler, TRUE);

    // Stop cleanly when parent closes stdin pipe (EOF).
    std::thread stdin_thread([] {
        HANDLE h_in = GetStdHandle(STD_INPUT_HANDLE);
        if (h_in == INVALID_HANDLE_VALUE || h_in == nullptr) {
            return;
        }
        DWORD type = GetFileType(h_in);
        if (type == FILE_TYPE_UNKNOWN) {
            return;
        }
        char buf[64];
        DWORD read = 0;
        while (ReadFile(h_in, buf, sizeof(buf), &read, nullptr) && read > 0) {
            // Drain any bytes; EOF stops capture.
        }
        g_stop.store(true, std::memory_order_release);
    });
    stdin_thread.detach();

    FILE* ts_file = nullptr;
    if (!opt.timestamps_path.empty()) {
        ts_file = std::fopen(opt.timestamps_path.c_str(), "wb");
        if (!ts_file) {
            std::fprintf(stderr, "ERROR cannot open timestamps file: %s\n", opt.timestamps_path.c_str());
            return 3;
        }
    }

    int exit_code = 0;
    try {
        init_apartment(apartment_type::multi_threaded);

        if (!GraphicsCaptureSession::IsSupported()) {
            std::fprintf(stderr, "ERROR Windows Graphics Capture is not supported on this system\n");
            if (ts_file) std::fclose(ts_file);
            return 4;
        }

        com_ptr<ID3D11Device> d3d_dev;
        com_ptr<ID3D11DeviceContext> d3d_ctx;
        IDirect3DDevice rt_dev = create_d3d_device(d3d_dev, d3d_ctx);

        GraphicsCaptureItem item = create_item_for_hwnd(opt.hwnd);
        if (!item) {
            std::fprintf(stderr, "ERROR failed to create GraphicsCaptureItem for HWND\n");
            if (ts_file) std::fclose(ts_file);
            return 2;
        }

        SizeInt32 item_size = item.Size();
        if (item_size.Width <= 0 || item_size.Height <= 0) {
            RECT rc{};
            if (GetClientRect(opt.hwnd, &rc) && (rc.right - rc.left) > 0 && (rc.bottom - rc.top) > 0) {
                item_size = {rc.right - rc.left, rc.bottom - rc.top};
            } else {
                std::fprintf(stderr, "ERROR target HWND has empty size\n");
                if (ts_file) std::fclose(ts_file);
                return 2;
            }
        }

        const int out_w = item_size.Width;
        const int out_h = item_size.Height;
        const size_t row_bytes = static_cast<size_t>(out_w) * 4;
        const size_t frame_bytes = row_bytes * static_cast<size_t>(out_h);

        // Emit capture dimensions on stderr immediately so parent can spawn ffmpeg.
        std::fprintf(stderr, "SIZE %d %d\n", out_w, out_h);
        std::fflush(stderr);
        if (!opt.out_size_path.empty()) {
            FILE* sf = std::fopen(opt.out_size_path.c_str(), "wb");
            if (sf) {
                std::fprintf(sf, "%d %d\n", out_w, out_h);
                std::fclose(sf);
            }
        }

        item.Closed([](auto&&, auto&&) {
            g_closed.store(true, std::memory_order_release);
            g_stop.store(true, std::memory_order_release);
        });

        auto pool = Direct3D11CaptureFramePool::CreateFreeThreaded(
            rt_dev, DirectXPixelFormat::B8G8R8A8UIntNormalized, 2, item_size);
        auto session = pool.CreateCaptureSession(item);

        // Disable yellow capture border on Win11+ if permitted; ignore on older builds or denied capability.
        try {
            session.IsBorderRequired(false);
        } catch (...) {
        }
        try {
            session.IsCursorCaptureEnabled(opt.cursor);
        } catch (...) {
        }

        std::mutex frame_mu;
        std::vector<uint8_t> latest_frame(frame_bytes, 0);
        std::vector<uint8_t> send_frame(frame_bytes, 0);
        std::atomic<bool> has_frame{false};
        com_ptr<ID3D11Texture2D> staging;
        int staging_w = 0, staging_h = 0;

        auto frame_revoker = pool.FrameArrived(auto_revoke,
            [&](Direct3D11CaptureFramePool const& sender, auto&&) {
                if (g_stop.load(std::memory_order_acquire)) return;
                Direct3D11CaptureFrame frame{nullptr};
                try {
                    frame = sender.TryGetNextFrame();
                } catch (...) {
                    return;
                }
                if (!frame) return;

                auto surface = frame.Surface();
                if (!surface) return;

                com_ptr<::Windows::Graphics::DirectX::Direct3D11::IDirect3DDxgiInterfaceAccess> access;
                try {
                    access = surface.as<::Windows::Graphics::DirectX::Direct3D11::IDirect3DDxgiInterfaceAccess>();
                } catch (...) {
                    return;
                }
                com_ptr<ID3D11Texture2D> tex;
                if (FAILED(access->GetInterface(guid_of<ID3D11Texture2D>(), tex.put_void())) || !tex) {
                    return;
                }

                D3D11_TEXTURE2D_DESC desc{};
                tex->GetDesc(&desc);
                if (desc.Width == 0 || desc.Height == 0) return;

                if (!staging || staging_w != static_cast<int>(desc.Width) || staging_h != static_cast<int>(desc.Height)) {
                    staging = nullptr;
                    D3D11_TEXTURE2D_DESC sd{};
                    sd.Width = desc.Width;
                    sd.Height = desc.Height;
                    sd.MipLevels = 1;
                    sd.ArraySize = 1;
                    sd.Format = desc.Format;
                    sd.SampleDesc.Count = 1;
                    sd.Usage = D3D11_USAGE_STAGING;
                    sd.CPUAccessFlags = D3D11_CPU_ACCESS_READ;
                    if (FAILED(d3d_dev->CreateTexture2D(&sd, nullptr, staging.put()))) {
                        return;
                    }
                    staging_w = static_cast<int>(desc.Width);
                    staging_h = static_cast<int>(desc.Height);
                }

                d3d_ctx->CopyResource(staging.get(), tex.get());

                D3D11_MAPPED_SUBRESOURCE mapped{};
                if (FAILED(d3d_ctx->Map(staging.get(), 0, D3D11_MAP_READ, 0, &mapped))) {
                    return;
                }

                const int copy_w = std::min(out_w, staging_w);
                const int copy_h = std::min(out_h, staging_h);
                const size_t copy_bytes = static_cast<size_t>(copy_w) * 4;
                {
                    std::lock_guard<std::mutex> lk(frame_mu);
                    if (copy_w < out_w || copy_h < out_h) {
                        std::memset(latest_frame.data(), 0, frame_bytes);
                    }
                    const uint8_t* src = static_cast<const uint8_t*>(mapped.pData);
                    for (int y = 0; y < copy_h; ++y) {
                        std::memcpy(latest_frame.data() + static_cast<size_t>(y) * row_bytes,
                                    src + static_cast<size_t>(y) * mapped.RowPitch,
                                    copy_bytes);
                    }
                    has_frame.store(true, std::memory_order_release);
                }
                d3d_ctx->Unmap(staging.get(), 0);
            });

        session.StartCapture();

        std::thread audio_thread;
        if (!opt.audio_out_path.empty()) {
            DWORD target_pid = opt.pid;
            if (target_pid == 0) {
                GetWindowThreadProcessId(opt.hwnd, &target_pid);
            }
            if (target_pid != 0) {
                audio_thread = std::thread(run_process_loopback_capture, target_pid, opt.audio_out_path, opt.max_seconds);
            } else {
                std::fprintf(stderr, "AUDIO_ERROR could not resolve target PID for HWND\n");
                std::fflush(stderr);
            }
        }

        const auto t_start = std::chrono::steady_clock::now();
        const auto frame_period = std::chrono::duration<double>(1.0 / static_cast<double>(opt.fps));
        auto next_tick = t_start;
        size_t frames_emitted = 0;

        // Wait briefly for the very first frame before starting CFR pacing.
        const auto first_deadline = t_start + std::chrono::duration<double>(std::min(5.0, opt.max_seconds));
        while (!has_frame.load(std::memory_order_acquire) &&
               !g_stop.load(std::memory_order_acquire) &&
               !g_closed.load(std::memory_order_acquire) &&
               IsWindow(opt.hwnd) &&
               std::chrono::steady_clock::now() < first_deadline) {
            std::this_thread::sleep_for(std::chrono::milliseconds(5));
        }

        if (has_frame.load(std::memory_order_acquire)) {
            next_tick = std::chrono::steady_clock::now();
            while (!g_stop.load(std::memory_order_acquire) && !g_closed.load(std::memory_order_acquire)) {
                if (!IsWindow(opt.hwnd)) {
                    g_closed.store(true, std::memory_order_release);
                    break;
                }
                auto now = std::chrono::steady_clock::now();
                double elapsed_s = std::chrono::duration<double>(now - t_start).count();
                if (elapsed_s >= opt.max_seconds) {
                    break;
                }

                {
                    std::lock_guard<std::mutex> lk(frame_mu);
                    std::memcpy(send_frame.data(), latest_frame.data(), frame_bytes);
                }

                if (!write_all(stdout, send_frame.data(), frame_bytes)) {
                    // Downstream pipe closed (e.g. ffmpeg exited).
                    break;
                }

                ++frames_emitted;
                if (ts_file) {
                    double ts_ms = elapsed_s * 1000.0;
                    LARGE_INTEGER qpc_now{};
                    QueryPerformanceCounter(&qpc_now);
                    std::fprintf(ts_file, "%s %.3f %lld\n", utc_now_iso_ms().c_str(), ts_ms,
                                 static_cast<long long>(qpc_now.QuadPart));
                }

                next_tick += std::chrono::duration_cast<std::chrono::steady_clock::duration>(frame_period);
                now = std::chrono::steady_clock::now();
                if (next_tick > now) {
                    auto remaining = next_tick - now;
                    // Sleep in small slices so stop/close interrupts promptly.
                    while (remaining > std::chrono::milliseconds(10) &&
                           !g_stop.load(std::memory_order_acquire) &&
                           !g_closed.load(std::memory_order_acquire)) {
                        std::this_thread::sleep_for(std::chrono::milliseconds(5));
                        now = std::chrono::steady_clock::now();
                        remaining = (next_tick > now) ? (next_tick - now) : std::chrono::steady_clock::duration::zero();
                    }
                    if (next_tick > now &&
                        !g_stop.load(std::memory_order_acquire) &&
                        !g_closed.load(std::memory_order_acquire)) {
                        std::this_thread::sleep_for(next_tick - now);
                    }
                } else if (now - next_tick > frame_period * 4) {
                    // Avoid spiral of catch-up bursts after a stall.
                    next_tick = now;
                }
            }
        }

        if (g_closed.load(std::memory_order_acquire)) {
            std::fprintf(stderr, "CLOSED\n");
            std::fflush(stderr);
        }
        std::fprintf(stderr, "FRAMES %zu\n", frames_emitted);
        std::fflush(stderr);

        frame_revoker.revoke();
        session.Close();
        pool.Close();
        if (audio_thread.joinable()) {
            g_stop.store(true, std::memory_order_release);
            audio_thread.join();
        }
    } catch (hresult_error const& e) {
        std::fprintf(stderr, "ERROR HRESULT 0x%08x: %ls\n",
                     static_cast<unsigned>(e.code().value), e.message().c_str());
        exit_code = 5;
    } catch (std::exception const& e) {
        std::fprintf(stderr, "ERROR %s\n", e.what());
        exit_code = 5;
    }

    if (ts_file) {
        std::fflush(ts_file);
        std::fclose(ts_file);
    }
    std::fflush(stdout);
    return exit_code;
}
