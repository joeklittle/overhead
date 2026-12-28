#include "live.h"

#include <windows.h>
#include <initguid.h>
#include <mmdeviceapi.h>
#include <audioclient.h>
#include <avrt.h>
#include <functiondiscoverykeys_devpkey.h>
#include <mmreg.h>
#include <ks.h>
#include <ksmedia.h>
#include <spatialaudioclient.h>
#include <wrl/client.h>
#include <xmmintrin.h>
#include <pmmintrin.h>

#include <algorithm>
#include <bit>
#include <cmath>
#include <cstdio>
#include <cstring>
#include <functional>
#include <mutex>
#include <stdexcept>
#include <thread>

using Microsoft::WRL::ComPtr;

namespace oh {

std::string spatialFormat(const std::wstring& endpointId);  // spatialformat.cpp
std::string spatialFormatNames();
std::string offersDtsX(const std::vector<std::string>& formats, const std::wstring& endpointId);

namespace {

constexpr int kRate = 48000;
constexpr int kLiveFft = 1024;
constexpr int kTaps = 32, kPhases = 256;
constexpr int kTarget = 1056;          // 22 ms: two sound-card periods plus a little
constexpr int kFellBehind = 1056 + 4800;  // more than 100 ms too late: jump forward
constexpr double kMaxCorrection = 0.004;

float meanSquareDb(const float* x, int n) {
    double s = 0;
    for (int i = 0; i < n; ++i) s += double(x[i]) * x[i];
    return static_cast<float>(10 * std::log10(s / std::max(1, n) + 1e-12));
}

}  // namespace

// ---- plain channels ---------------------------------------------------------

PlainMap::PlainMap(unsigned mask, int channels) : channel(channels) {
    constexpr unsigned kFront[2] = {SPEAKER_FRONT_LEFT, SPEAKER_FRONT_RIGHT}, kSide[2] = {SPEAKER_SIDE_LEFT, SPEAKER_SIDE_RIGHT},
                       kBack[2] = {SPEAKER_BACK_LEFT, SPEAKER_BACK_RIGHT}, kTopFront[2] = {SPEAKER_TOP_FRONT_LEFT, SPEAKER_TOP_FRONT_RIGHT},
                       kTopRear[2] = {SPEAKER_TOP_BACK_LEFT, SPEAKER_TOP_BACK_RIGHT};
    constexpr float kLess = 0.70710678f;
    struct Way { unsigned speaker; float gain; };
    // Sends a channel to the first of these speakers that the device has.
    auto send = [&](int from, std::initializer_list<Way> ways) {
        for (const Way& w : ways) {
            const int k = std::popcount(mask & (w.speaker - 1));  // the order of the channels is the order of the bits
            if (!(mask & w.speaker) || k >= channels) continue;
            channel[k].push_back({from, w.gain});
            return true;
        }
        return false;
    };
    for (int s : {0, 1}) {
        const Way alone{SPEAKER_FRONT_CENTER, kLess};  // a device with a single speaker
        send(oL + s, {{kFront[s], 1}, alone});
        send(oLS + s, {{kSide[s], 1}, {kBack[s], 1}, {kFront[s], kLess}, alone});
        send(oLB + s, {{kBack[s], 1}, {kSide[s], 1}, {kFront[s], kLess}, alone});
        send(oTFL + s, {{kTopFront[s], 1}, {kFront[s], kLess}, alone});
        send(oTRL + s, {{kTopRear[s], 1}, {kTopFront[s], 1}, {kSide[s], kLess}, {kBack[s], kLess}, {kFront[s], kLess}, alone});
    }
    if (!send(oC, {{SPEAKER_FRONT_CENTER, 1}}))
        for (unsigned speaker : kFront) send(oC, {{speaker, kLess}});
    send(oLFE, {{SPEAKER_LOW_FREQUENCY, 1}});
    heights = (mask & kTopFront[0]) != 0;
}

void PlainMap::mix(const float* const in[NOUT], float* out, int frames) const {
    const int n = static_cast<int>(channel.size());
    std::fill_n(out, frames * n, 0.0f);
    for (int c = 0; c < n; ++c)
        for (const Part& p : channel[c])
            for (int i = 0; i < frames; ++i) out[i * n + c] += p.gain * in[p.from][i];
}

std::vector<int> PlainMap::own() const {
    std::vector<int> all;
    for (const auto& parts : channel) {
        const auto p = std::find_if(parts.begin(), parts.end(), [](const Part& p) { return p.gain == 1; });
        if (p != parts.end()) all.push_back(p->from);
    }
    return all;
}

// ---- speaker test -----------------------------------------------------------

namespace {

// Once around the room, then the ceiling.
const struct { int channel; const char* place; } kRound[NOUT] = {
    {oL, "front left"}, {oC, "center"}, {oR, "front right"}, {oRS, "side right"}, {oRB, "rear right"}, {oLB, "rear left"}, {oLS, "side left"},
    {oTFL, "ceiling, front left"}, {oTFR, "ceiling, front right"}, {oTRR, "ceiling, rear right"}, {oTRL, "ceiling, rear left"}, {oLFE, "subwoofer"}};
constexpr int kTurn = kRate * 5 / 2, kPause = kRate * 3 / 5;  // 2.5 s for each, and it starts with a pause

}  // namespace

SpeakerTest::SpeakerTest(const std::vector<int>& speakers, float gain) : gain_(gain) {
    for (int k = 0; k < NOUT; ++k)
        if (std::find(speakers.begin(), speakers.end(), kRound[k].channel) != speakers.end()) turns_.push_back(k);
}

const char* SpeakerTest::place() const {
    const size_t turn = static_cast<size_t>(at_ / kTurn);
    return turn < turns_.size() ? kRound[turns_[turn]].place : nullptr;
}

void SpeakerTest::pull(float* const out[NOUT], int frames) {
    for (int c = 0; c < NOUT; ++c) std::fill_n(out[c], frames, 0.0f);
    long long at = at_;
    for (int i = 0; i < frames && place(); ++i, at_ = ++at) {
        const int in = static_cast<int>(at % kTurn) - kPause;
        if (in < 0) continue;
        const int c = kRound[turns_[at / kTurn]].channel;
        // pink noise at -26 dBFS, for the subwoofer a deep tone that is as strong
        seed_ = seed_ * 1664525 + 1013904223;
        const float white = seed_ / 2147483648.0f - 1;
        pink_[0] = 0.99765f * pink_[0] + 0.0990460f * white;
        pink_[1] = 0.96300f * pink_[1] + 0.2965164f * white;
        pink_[2] = 0.57000f * pink_[2] + 1.0526913f * white;
        const float noise = 0.0288f * (pink_[0] + pink_[1] + pink_[2] + 0.1848f * white);
        const float tone = 0.0709f * static_cast<float>(std::sin(2 * 3.14159265358979323846 * 50 * in / kRate));
        const float edge = std::min({1.0f, in / 960.0f, (kTurn - kPause - in) / 960.0f});  // 20 ms
        out[c][i] = gain_ * edge * (c == oLFE ? tone : noise);
    }
}

// ---- buffer between the two devices -----------------------------------------

struct LiveChain::Ring {
    static constexpr size_t kSize = 1 << 16;
    Ring() {
        for (auto& c : ch) c.assign(kSize, 0);
    }
    std::vector<float> ch[NLIVE];
    std::atomic<size_t> written{0}, read{0};
    size_t level() const { return written.load(std::memory_order_acquire) - read.load(std::memory_order_acquire); }
};

LiveChain::LiveChain(float strength, bool oneBack)
    : oneBack_(oneBack), engine_([&] {
          EngineConfig c;
          c.fft = kLiveFft;
          c.strength = std::clamp(strength, 0.0f, 1.5f);
          return c;
      }()),
      limiter_(NOUT), ring_(std::make_unique<Ring>()) {
    kernel_.resize((kPhases + 1) * kTaps);
    auto bessel = [](double x) {
        double sum = 1, term = 1;
        for (int k = 1; k < 30; ++k) term *= (x / (2 * k)) * (x / (2 * k)), sum += term;
        return sum;
    };
    for (int p = 0; p <= kPhases; ++p) {
        double sum = 0;
        for (int t = 0; t < kTaps; ++t) {
            const double x = t - (kTaps / 2 - 1) - double(p) / kPhases;
            const double y = 3.14159265358979323846 * x * 0.96, r = x / (kTaps / 2);
            const double w = std::fabs(r) >= 1 ? 0 : bessel(7.5 * std::sqrt(1 - r * r)) / bessel(7.5);
            const double v = (std::fabs(y) < 1e-9 ? 1 : std::sin(y) / y) * w;
            kernel_[p * kTaps + t] = static_cast<float>(v);
            sum += v;
        }
        for (int t = 0; t < kTaps; ++t) kernel_[p * kTaps + t] /= static_cast<float>(sum);
    }
    for (auto& v : hopIn_) v.assign(engine_.hop(), 0);
    for (auto& v : hopOut_) v.assign(engine_.hop(), 0);
    for (auto& v : own_) v.assign(engine_.latency() + engine_.hop(), 0);
    level_ = kTarget;
}

LiveChain::~LiveChain() = default;

void LiveChain::push(const float* const ch[NLIVE], int frames) {
    Ring& r = *ring_;
    const size_t w = r.written.load(std::memory_order_relaxed);
    if (w - r.read.load(std::memory_order_acquire) + frames > Ring::kSize) return;  // the reader has stopped
    for (int c = 0; c < NLIVE; ++c)
        for (int i = 0; i < frames; ++i) r.ch[c][(w + i) & (Ring::kSize - 1)] = ch[c] ? plausible(ch[c][i]) : 0.0f;
    if (oneBack_) {
        // The single back channel comes on the left one of the back pair, or of the only pair of a 5.1 device, with
        // nothing on the right one. Sound there means that another track was chosen in the player, one with a real pair.
        const int left = ch[LB] ? LB : LS, right = left + 1;
        auto sound = [&](int c) { return ch[c] && std::any_of(ch[c], ch[c] + frames, [](float x) { return std::fabs(plausible(x)) > 1e-5f; }); };
        if (sound(right)) alone_ = 0;
        else if (sound(left)) alone_ += frames;
        const float before = spread_;
        spread_ = alone_ > kRate * 3 ? 1.0f : 0.0f;
        for (int i = 0; i < frames; ++i) {
            const float part = before + (spread_ - before) * (i + 1) / frames;
            float &l = r.ch[left][(w + i) & (Ring::kSize - 1)], &rr = r.ch[right][(w + i) & (Ring::kSize - 1)];
            rr = rr * (1 - part) + l * part * 0.70710678f;
            l *= 1 - part + part * 0.70710678f;
        }
    }
    r.written.store(w + frames, std::memory_order_release);
}

// Decides what kind of source is playing. A discrete centre or surround signal
// counts at once. Its absence counts after 3 s if it was never there, after
// 30 s if it was: a quiet scene must not change the sound picture.
void LiveChain::watchSource(const float* const ch[NLIVE], int frames) {
    const double dt = double(frames) / kRate;
    auto loud = [&](int c) { return meanSquareDb(ch[c], frames) > -66; };
    const bool front = loud(L) || loud(R), centre = loud(C), side = loud(LS) || loud(RS), back = loud(LB) || loud(RB);
    const bool top = loud(NIN) || loud(NIN + 1) || loud(NIN + 2) || loud(NIN + 3);
    sinceFront_ = front || centre || side || back || top ? 0 : sinceFront_ + dt;
    if (sinceFront_ > 10) {
        seenCentre_ = seenSide_ = seenBack_ = seenTop_ = seenOwn_ = false;
        sinceCentre_ = sinceSide_ = sinceBack_ = sinceTop_ = sinceOwn_ = 0;
    }
    auto follow = [&](bool on, bool playing, double& since, bool& seen, float& want) {
        if (on) since = 0, seen = true, want = 1;
        else if (playing) {
            since += dt;
            if (since > (seen ? 30 : 3)) want = 0;
        }
    };
    follow(centre, front, sinceCentre_, seenCentre_, want_.centre);
    follow(side || back, front, sinceSide_, seenSide_, want_.surround);
    follow(back, front || side, sinceBack_, seenBack_, want_.back);
    follow(side, back, sinceOwn_, seenOwn_, wantOwn_);
    follow(top, front || side, sinceTop_, seenTop_, want_.top);
    auto move = [&](float& now, float want) {
        const float step = static_cast<float>(dt / (want > now ? 0.2 : 1.5));
        now = want > now ? std::min(want, now + step) : std::max(want, now - step);
    };
    move(now_.centre, std::max(want_.centre, want_.surround));  // an empty centre beside real surrounds stays empty
    move(now_.surround, want_.surround);
    move(sidesOwn_, wantOwn_);
    move(now_.back, std::min(want_.back, wantOwn_));
    move(now_.top, want_.top);
    engine_.setPresence(now_);
    sC_ = now_.centre, sS_ = now_.surround, sB_ = now_.back, sOwn_ = now_.top;
}

void LiveChain::makeHop() {
    Ring& r = *ring_;
    const int hop = engine_.hop();
    size_t have = r.level();
    // Sound that broke off and turns up again within 0.3 s means this was a fault. When a
    // player stops by itself, Windows delivers silence for a moment before nothing comes.
    if (ranDry_ && r.written.load(std::memory_order_acquire) != dryAt_) {
        ranDry_ = false;
        if (dry_ < kRate * 3 / 10 && brokeOff_) ++gaps_;
    }
    if (have > static_cast<size_t>(kFellBehind)) {
        r.read.fetch_add(have - kTarget, std::memory_order_release);
        have = kTarget;
        level_ = kTarget;
        if (!filling_) ++skips_;  // before the first sound it is only the output that took its time to open
    }
    if (filling_ && have >= static_cast<size_t>(kTarget)) {
        filling_ = false;
        level_ = static_cast<double>(have);
        dry_ = 0;
    }
    const size_t need = static_cast<size_t>(std::ceil(at_ + hop * ratio_)) + kTaps;
    if (!filling_ && have < need) {
        filling_ = ranDry_ = true;  // paused, or the source was late
        brokeOff_ = sinceFront_ < 0.1;
        dryAt_ = r.written.load(std::memory_order_acquire);
        dry_ = 0;
    }
    if (filling_) {
        for (auto& v : hopIn_) std::fill(v.begin(), v.end(), 0.0f);
        dry_ += hop;
    } else {
        // The two devices run on different clocks. Follow the slow trend of the
        // buffer level and read a few parts per million faster or slower.
        const double dt = double(hop) / kRate;
        level_ += (double(have) - level_) * std::min(1.0, dt / 1.0);
        const double error = (level_ - kTarget) / kRate;
        integral_ = std::clamp(integral_ + error * dt * 0.0025, -kMaxCorrection, kMaxCorrection);
        ratio_ = 1 + std::clamp(0.1 * error + integral_, -kMaxCorrection, kMaxCorrection);

        const size_t base = r.read.load(std::memory_order_relaxed), mask = Ring::kSize - 1;
        double at = at_;
        for (int i = 0; i < hop; ++i, at += ratio_) {
            const size_t whole = static_cast<size_t>(at);
            const double fine = (at - whole) * kPhases;
            const int row = static_cast<int>(fine);
            const float mix = static_cast<float>(fine - row);
            const float *k0 = &kernel_[row * kTaps], *k1 = k0 + kTaps;
            float k[kTaps];
            for (int t = 0; t < kTaps; ++t) k[t] = k0[t] + (k1[t] - k0[t]) * mix;
            for (int c = 0; c < NLIVE; ++c) {
                const float* x = r.ch[c].data();
                float v = 0;
                for (int t = 0; t < kTaps; ++t) v += x[(base + whole + t) & mask] * k[t];
                hopIn_[c][i] = v * 0.70710678f;  // room for a centre made from two equal channels
            }
        }
        const size_t used = static_cast<size_t>(at);
        at_ = at - used;
        r.read.store(base + used, std::memory_order_release);
        sBuffer_ = level_ * 1000 / kRate;
        sPpm_ = (ratio_ - 1) * 1e6;
    }

    const float* ip[NLIVE];
    float* op[NOUT];
    for (int c = 0; c < NLIVE; ++c) ip[c] = hopIn_[c].data();
    for (int c = 0; c < NOUT; ++c) op[c] = hopOut_[c].data();
    watchSource(ip, hop);
    // Players and games put the surrounds of 5.1 sound on the back pair of a 7.1
    // device, and its sides stay silent. They belong to the sides.
    for (int c = 0; c < 2 && sidesOwn_ < 1; ++c)
        for (int i = 0; i < hop; ++i) {
            const float moved = (1 - sidesOwn_) * hopIn_[LB + c][i];
            hopIn_[LS + c][i] += moved;
            hopIn_[LB + c][i] -= moved;
        }
    engine_.process(ip, op);
    for (int c = 0; c < NLIVE - NIN; ++c) {
        auto& h = own_[c];
        std::copy(h.begin() + hop, h.end(), h.begin());
        std::copy_n(ip[NIN + c], hop, h.end() - hop);
        for (int i = 0; i < hop; ++i) op[oTFL + c][i] += h[i];
    }
    limiter_.process(op, hop);
    float in = -120, top = -120;
    for (int c = 0; c < NLIVE; ++c) in = std::max(in, meanSquareDb(ip[c], hop));
    for (int c = oTFL; c <= oTRR; ++c) top = std::max(top, meanSquareDb(op[c], hop));
    sIn_ = std::max(in, sIn_ - 0.3f);
    sTop_ = std::max(top, sTop_ - 0.3f);
    for (int c = 0; c < NOUT; ++c) queue_[c].insert(queue_[c].end(), op[c], op[c] + hop);
    queued_ += hop;
}

void LiveChain::pull(float* const out[NOUT], int frames) {
    // Far below anything that can be heard, numbers cost a processor many times the work. Now they count as zero. This holds for one thread only.
    _MM_SET_FLUSH_ZERO_MODE(_MM_FLUSH_ZERO_ON);
    _MM_SET_DENORMALS_ZERO_MODE(_MM_DENORMALS_ZERO_ON);
    while (queued_ < frames) makeHop();
    for (int c = 0; c < NOUT; ++c) {
        std::copy_n(queue_[c].begin(), frames, out[c]);
        queue_[c].erase(queue_[c].begin(), queue_[c].begin() + frames);
    }
    queued_ -= frames;
}

LiveChain::Status LiveChain::status() const {
    const double chain = (engine_.latency() + engine_.hop() / 2.0 + limiter_.latency() + kTaps / 2.0) * 1000 / kRate;
    return {sBuffer_, kTarget * 1000.0 / kRate, sPpm_, sBuffer_ + chain, gaps_, skips_, sC_, sS_, sB_, sOwn_, sIn_, sTop_};
}

// ---- Windows sound devices --------------------------------------------------

namespace {

void check(HRESULT hr, const char* what) {
    if (SUCCEEDED(hr)) return;
    char t[256];
    std::snprintf(t, sizeof t, "%s (code 0x%08lX)", what, static_cast<unsigned long>(hr));
    throw std::runtime_error(t);
}

std::string utf8(const std::wstring& s) {
    if (s.empty()) return {};
    std::string out(WideCharToMultiByte(CP_UTF8, 0, s.data(), (int)s.size(), nullptr, 0, nullptr, nullptr), 0);
    WideCharToMultiByte(CP_UTF8, 0, s.data(), (int)s.size(), out.data(), (int)out.size(), nullptr, nullptr);
    return out;
}

std::string quoted(const std::wstring& s) {
    std::string out = "\"";
    for (char ch : utf8(s)) {
        if (ch == '"' || ch == '\\') out += '\\';
        if (static_cast<unsigned char>(ch) >= 0x20) out += ch;
    }
    return out + "\"";
}

struct Format {
    WAVEFORMATEX* p = nullptr;
    ~Format() { CoTaskMemFree(p); }
    DWORD mask() const {
        const DWORD said = p->wFormatTag == WAVE_FORMAT_EXTENSIBLE ? reinterpret_cast<WAVEFORMATEXTENSIBLE*>(p)->dwChannelMask : 0;
        if (said) return said;
        switch (p->nChannels) {
            case 1: return KSAUDIO_SPEAKER_MONO;
            case 4: return KSAUDIO_SPEAKER_QUAD;
            case 6: return KSAUDIO_SPEAKER_5POINT1_SURROUND;
            case 8: return KSAUDIO_SPEAKER_7POINT1_SURROUND;
            default: return KSAUDIO_SPEAKER_STEREO;
        }
    }
};

// What Overhead reads and writes: the device's own channels as 32-bit floating point at 48 kHz.
WAVEFORMATEXTENSIBLE ownFormat(const Format& mix) {
    WAVEFORMATEXTENSIBLE f{};
    f.Format.wFormatTag = WAVE_FORMAT_EXTENSIBLE;
    f.Format.nChannels = mix.p->nChannels;
    f.Format.nSamplesPerSec = kRate;
    f.Format.wBitsPerSample = 32;
    f.Format.nBlockAlign = static_cast<WORD>(f.Format.nChannels * 4);
    f.Format.nAvgBytesPerSec = kRate * f.Format.nBlockAlign;
    f.Format.cbSize = 22;
    f.Samples.wValidBitsPerSample = 32;
    f.dwChannelMask = mix.mask();
    f.SubFormat = KSDATAFORMAT_SUBTYPE_IEEE_FLOAT;
    return f;
}

constexpr DWORD kConvert = AUDCLNT_STREAMFLAGS_EVENTCALLBACK | AUDCLNT_STREAMFLAGS_AUTOCONVERTPCM | AUDCLNT_STREAMFLAGS_SRC_DEFAULT_QUALITY;

ComPtr<IMMDeviceEnumerator> enumerator() {
    ComPtr<IMMDeviceEnumerator> e;
    check(CoCreateInstance(__uuidof(MMDeviceEnumerator), nullptr, CLSCTX_ALL, IID_PPV_ARGS(&e)), "Windows sound is not available");
    return e;
}

const AudioObjectType kObject[NOUT] = {
    AudioObjectType_FrontLeft, AudioObjectType_FrontRight, AudioObjectType_FrontCenter, AudioObjectType_LowFrequency,
    AudioObjectType_SideLeft, AudioObjectType_SideRight, AudioObjectType_BackLeft, AudioObjectType_BackRight,
    AudioObjectType_TopFrontLeft, AudioObjectType_TopFrontRight, AudioObjectType_TopBackLeft, AudioObjectType_TopBackRight};

// Which of our input slots a device channel feeds. A 5.1 device may call its
// surrounds "back": without side channels they are the surrounds.
std::vector<int> slotMap(DWORD mask, int channels) {
    std::vector<int> map;
    const bool hasSides = mask & (SPEAKER_SIDE_LEFT | SPEAKER_SIDE_RIGHT);
    for (DWORD bit = 1; bit && static_cast<int>(map.size()) < channels; bit <<= 1) {
        if (!(mask & bit)) continue;
        switch (bit) {
            case SPEAKER_FRONT_LEFT: map.push_back(L); break;
            case SPEAKER_FRONT_RIGHT: map.push_back(R); break;
            case SPEAKER_FRONT_CENTER: map.push_back(C); break;
            case SPEAKER_LOW_FREQUENCY: map.push_back(LFE); break;
            case SPEAKER_SIDE_LEFT: map.push_back(LS); break;
            case SPEAKER_SIDE_RIGHT: map.push_back(RS); break;
            case SPEAKER_BACK_LEFT: map.push_back(hasSides ? LB : LS); break;
            case SPEAKER_BACK_RIGHT: map.push_back(hasSides ? RB : RS); break;
            case SPEAKER_TOP_FRONT_LEFT: map.push_back(NIN); break;
            case SPEAKER_TOP_FRONT_RIGHT: map.push_back(NIN + 1); break;
            case SPEAKER_TOP_BACK_LEFT: map.push_back(NIN + 2); break;
            case SPEAKER_TOP_BACK_RIGHT: map.push_back(NIN + 3); break;
            default: map.push_back(-1);
        }
    }
    while (static_cast<int>(map.size()) < channels) map.push_back(-1);
    return map;
}

}  // namespace

// Every output that is connected, and those in "also" even if they are switched off.
int listDevices(const std::vector<std::wstring>& also) {
    CoInitializeEx(nullptr, COINIT_MULTITHREADED);
    auto e = enumerator();
    std::wstring preset;
    ComPtr<IMMDevice> d;
    LPWSTR id = nullptr;
    if (SUCCEEDED(e->GetDefaultAudioEndpoint(eRender, eConsole, &d)) && SUCCEEDED(d->GetId(&id))) {
        preset = id;
        CoTaskMemFree(id);
    }
    ComPtr<IMMDeviceCollection> all;
    check(e->EnumAudioEndpoints(eRender, DEVICE_STATE_ACTIVE, &all), "cannot list sound devices");
    UINT count = 0;
    all->GetCount(&count);
    std::vector<std::wstring> ids;
    for (UINT i = 0; i < count; ++i) {
        d.Reset();
        if (FAILED(all->Item(i, &d)) || FAILED(d->GetId(&id))) continue;
        ids.push_back(id);
        CoTaskMemFree(id);
    }
    const size_t connected = ids.size();
    for (const auto& a : also)
        if (std::find(ids.begin(), ids.end(), a) == ids.end()) ids.push_back(a);
    std::string json = "[";
    for (size_t i = 0; i < ids.size(); ++i) {
        const std::wstring& devId = ids[i];
        d.Reset();
        if (FAILED(e->GetDevice(devId.c_str(), &d))) continue;
        ComPtr<IPropertyStore> props;
        d->OpenPropertyStore(STGM_READ, &props);
        auto text = [&](const PROPERTYKEY& key) {
            PROPVARIANT v;
            PropVariantInit(&v);
            std::wstring s;
            if (props && SUCCEEDED(props->GetValue(key, &v)) && v.vt == VT_LPWSTR) s = v.pwszVal;
            PropVariantClear(&v);
            return s;
        };
        std::wstring name = text(PKEY_Device_FriendlyName);
        if (name.empty()) name = L"(no name)";
        const bool software = text(PKEY_Device_EnumeratorName) == L"ROOT";  // no piece of equipment: made by a program
        std::vector<std::string> formats;  // the spatial sound formats that Windows offers for it
        for (DWORD at = 2; props; ++at) {
            PROPVARIANT v;
            PropVariantInit(&v);
            const bool one = SUCCEEDED(props->GetValue({{0xa45429a4, 0xaa63, 0x4480, {0xb7, 0xf8, 0x3f, 0x25, 0x52, 0xda, 0xee, 0x93}}, at}, &v)) && v.vt == VT_BLOB;
            if (one) formats.emplace_back(reinterpret_cast<const char*>(v.blob.pBlobData), v.blob.cbSize);
            PropVariantClear(&v);
            if (!one) break;
        }
        int channels = 0, rate = 0;
        ComPtr<IAudioClient> ac;
        Format mix;
        UINT32 objects = 0;
        AudioObjectType native = AudioObjectType_None;
        ComPtr<ISpatialAudioClient> sac;
        if (i < connected) {
            if (SUCCEEDED(d->Activate(__uuidof(IAudioClient), CLSCTX_ALL, nullptr, &ac)) && SUCCEEDED(ac->GetMixFormat(&mix.p)))
                channels = mix.p->nChannels, rate = mix.p->nSamplesPerSec;
            if (SUCCEEDED(d->Activate(__uuidof(ISpatialAudioClient), CLSCTX_INPROC_SERVER, nullptr, &sac))) {
                sac->GetMaxDynamicObjectCount(&objects);
                sac->GetNativeStaticObjectTypeMask(&native);
            }
        }
        const bool heights = native & (AudioObjectType_TopFrontLeft | AudioObjectType_TopBackLeft);
        char t[320];
        std::snprintf(t, sizeof t, ",\"connected\":%s,\"software\":%s,\"channels\":%d,\"rate\":%d,\"spatial\":\"%s\",\"dtsx\":\"%s\",\"dynamicObjects\":%u,\"nativeHeights\":%s,\"default\":%s}",
                      i < connected ? "true" : "false", software ? "true" : "false", channels, rate, i < connected ? spatialFormat(devId).c_str() : "unknown", offersDtsX(formats, devId).c_str(), objects,
                      heights ? "true" : "false", devId == preset ? "true" : "false");
        json += (json.size() > 1 ? "," : "") + std::string("{\"id\":") + quoted(devId) + ",\"name\":" + quoted(name) + t;
    }
    std::printf("%s]\n", json.c_str());
    return 0;
}

namespace {

void captureLoop(IMMDevice* device, LiveChain& chain, std::atomic<bool>& stop, std::string& fault) {
    try {
        CoInitializeEx(nullptr, COINIT_MULTITHREADED);
        ComPtr<IAudioClient> ac;
        check(device->Activate(__uuidof(IAudioClient), CLSCTX_ALL, nullptr, &ac), "cannot open the source device");
        Format mix;
        check(ac->GetMixFormat(&mix.p), "cannot read the source device's format");
        const int channels = mix.p->nChannels;
        const auto map = slotMap(mix.mask(), channels);
        const auto want = ownFormat(mix);
        check(ac->Initialize(AUDCLNT_SHAREMODE_SHARED, AUDCLNT_STREAMFLAGS_LOOPBACK | kConvert, 2000000, 0, &want.Format, nullptr), "cannot listen to the source device");
        HANDLE ready = CreateEventW(nullptr, FALSE, FALSE, nullptr);
        check(ac->SetEventHandle(ready), "cannot listen to the source device");
        ComPtr<IAudioCaptureClient> cap;
        check(ac->GetService(IID_PPV_ARGS(&cap)), "cannot listen to the source device");
        DWORD task = 0;
        HANDLE mm = AvSetMmThreadCharacteristicsW(L"Pro Audio", &task);
        check(ac->Start(), "cannot start listening");
        std::vector<float> ch[NLIVE];
        while (!stop) {
            // Nothing arrives while nothing plays, so the wait has to end by itself too.
            UINT32 waiting = 0;
            check(cap->GetNextPacketSize(&waiting), "the source device went away");
            if (!waiting) {
                WaitForSingleObject(ready, 20);
                continue;
            }
            BYTE* data;
            UINT32 frames;
            DWORD state;
            check(cap->GetBuffer(&data, &frames, &state, nullptr, nullptr), "the source device went away");
            const float* x = reinterpret_cast<const float*>(data);
            const float* ptr[NLIVE] = {};
            for (int c = 0; c < channels; ++c) {
                if (map[c] < 0) continue;
                auto& v = ch[map[c]];
                v.assign(frames, 0);
                if (!(state & AUDCLNT_BUFFERFLAGS_SILENT))
                    for (UINT32 i = 0; i < frames; ++i) v[i] = x[i * channels + c];
                ptr[map[c]] = v.data();
            }
            chain.push(ptr, static_cast<int>(frames));
            cap->ReleaseBuffer(frames);
        }
        ac->Stop();
        if (mm) AvRevertMmThreadCharacteristics(mm);
        CloseHandle(ready);
    } catch (const std::exception& e) {
        fault = e.what();
        stop = true;
    }
}

using Pull = std::function<void(float* const out[NOUT], int frames)>;

// The way out. Either all twelve channels go to a spatial sound format as fixed
// objects, or the device gets its plain channels, and what it does with them is up to it.
struct Output {
    HANDLE ready = CreateEventW(nullptr, FALSE, FALSE, nullptr);  // Windows wants sound
    std::string name;
    ComPtr<ISpatialAudioClient> spatial;
    ComPtr<ISpatialAudioObjectRenderStream> objects;
    ComPtr<ISpatialAudioObject> object[NOUT];
    ComPtr<IAudioClient> client;
    ComPtr<IAudioRenderClient> buffer;
    PlainMap map;
    UINT32 size = 0;

    ~Output() { CloseHandle(ready); }
    bool heights() const { return objects || map.heights; }
    void open(IMMDevice* device, const std::string& format);
    bool openObjects(IMMDevice* device, bool known);
    void openPlain(IMMDevice* device);
    void run(const Pull& pull, const std::atomic<bool>& stop);
};

void Output::open(IMMDevice* device, const std::string& format) {
    name = format;
    const bool known = format != "unknown" && format != "other spatial format";
    if (format != "off" && format != "unsupported" && openObjects(device, known)) return;
    openPlain(device);
}

// Returns false if no spatial sound format is switched on. Windows takes the twelve channels
// even then, and folds the ceiling into the front. If the name of the format does not tell,
// the number of moving sounds does: without a format there are none.
bool Output::openObjects(IMMDevice* device, bool known) {
    if (FAILED(device->Activate(__uuidof(ISpatialAudioClient), CLSCTX_INPROC_SERVER, nullptr, &spatial))) return false;
    UINT32 moving = 0;
    if (!known && (FAILED(spatial->GetMaxDynamicObjectCount(&moving)) || !moving)) return false;
    ComPtr<IAudioFormatEnumerator> formats;
    check(spatial->GetSupportedAudioObjectFormatEnumerator(&formats), "cannot read the output's formats");
    Format first;
    check(formats->GetFormat(0, &first.p), "cannot read the output's formats");
    if (first.p->nSamplesPerSec != kRate || first.p->wBitsPerSample != 32) throw std::runtime_error("the output does not run at 48 kHz");
    SpatialAudioObjectRenderStreamActivationParams p{};
    p.ObjectFormat = first.p;
    int mask = 0;
    for (auto t : kObject) mask |= t;
    p.StaticObjectTypeMask = static_cast<AudioObjectType>(mask);
    p.Category = AudioCategory_Movie;
    p.EventHandle = ready;
    PROPVARIANT v;
    PropVariantInit(&v);
    v.vt = VT_BLOB;
    v.blob.cbSize = sizeof p;
    v.blob.pBlobData = reinterpret_cast<BYTE*>(&p);
    const HRESULT hr = spatial->ActivateSpatialAudioStream(&v, IID_PPV_ARGS(&objects));
    if (hr == SPTLAUDCLNT_E_STREAM_NOT_AVAILABLE) return false;
    check(hr, "Windows refused the spatial stream");
    for (int c = 0; c < NOUT; ++c) check(objects->ActivateSpatialAudioObject(kObject[c], &object[c]), "Windows refused a speaker position");
    return true;
}

void Output::openPlain(IMMDevice* device) {
    check(device->Activate(__uuidof(IAudioClient), CLSCTX_ALL, nullptr, &client), "cannot open the output");
    Format mix;
    check(client->GetMixFormat(&mix.p), "cannot read the output's format");
    const auto want = ownFormat(mix);
    const int channels = want.Format.nChannels;
    map = PlainMap(want.dwChannelMask, channels);
    check(client->Initialize(AUDCLNT_SHAREMODE_SHARED, kConvert, 200000, 0, &want.Format, nullptr), "Windows refused the output");
    check(client->SetEventHandle(ready), "Windows refused the output");
    check(client->GetBufferSize(&size), "Windows refused the output");
    check(client->GetService(IID_PPV_ARGS(&buffer)), "Windows refused the output");
    name = map.heights && channels == 12 ? "plain 7.1.4" : channels == 8 ? "plain 7.1" : channels == 6 ? "plain 5.1" : channels == 2 ? "plain stereo"
         : std::to_string(channels) + " plain channels";
}

void Output::run(const Pull& pull, const std::atomic<bool>& stop) {
    check(objects ? objects->Start() : client->Start(), "cannot start the output");
    std::vector<float> own[NOUT];
    while (!stop) {
        if (WaitForSingleObject(ready, 500) != WAIT_OBJECT_0) throw std::runtime_error("the output stopped asking for sound");
        float* out[NOUT];
        UINT32 frames = 0;
        BYTE* data;
        if (objects) {
            UINT32 dynamic = 0, bytes;
            check(objects->BeginUpdatingAudioObjects(&dynamic, &frames), "the output went away");
            for (int c = 0; c < NOUT; ++c) {
                check(object[c]->GetBuffer(&data, &bytes), "the output went away");
                out[c] = reinterpret_cast<float*>(data);
            }
            pull(out, static_cast<int>(frames));
            check(objects->EndUpdatingAudioObjects(), "the output went away");
        } else {
            UINT32 waiting = 0;
            check(client->GetCurrentPadding(&waiting), "the output went away");
            frames = size - waiting;
            if (!frames) continue;
            for (int c = 0; c < NOUT; ++c) own[c].resize(frames), out[c] = own[c].data();
            pull(out, static_cast<int>(frames));
            check(buffer->GetBuffer(frames, &data), "the output went away");
            map.mix(out, reinterpret_cast<float*>(data), static_cast<int>(frames));
            check(buffer->ReleaseBuffer(frames, 0), "the output went away");
        }
    }
    if (objects) objects->Stop();
    else client->Stop();
}

void renderLoop(Output& output, const Pull& pull, std::atomic<bool>& stop, std::string& fault) {
    try {
        CoInitializeEx(nullptr, COINIT_MULTITHREADED);
        DWORD task = 0;
        HANDLE mm = AvSetMmThreadCharacteristicsW(L"Pro Audio", &task);
        output.run(pull, stop);
        if (mm) AvRevertMmThreadCharacteristics(mm);
    } catch (const std::exception& e) {
        fault = e.what();
        stop = true;
    }
}

}  // namespace

int runLive(const LiveOptions& o) {
    CoInitializeEx(nullptr, COINIT_MULTITHREADED);
    if (o.from.empty() || o.to.empty()) throw std::runtime_error("choose a source and an output device");
    if (o.from == o.to) throw std::runtime_error("source and output must be two different devices");
    auto e = enumerator();
    ComPtr<IMMDevice> from, to;
    // Windows still knows a device that is unplugged or switched off. Only its state tells.
    auto open = [&](const std::wstring& id, ComPtr<IMMDevice>& device, const char* missing) {
        DWORD state = 0;
        check(e->GetDevice(id.c_str(), &device), missing);
        check(device->GetState(&state), missing);
        if (state != DEVICE_STATE_ACTIVE) throw std::runtime_error(missing);
    };
    const bool testing = o.from == L"test";
    if (!testing) open(o.from, from, "the source device is not connected");
    open(o.to, to, "the output device is not connected or is switched off");
    Output output;
    output.open(to.Get(), spatialFormat(o.to));

    // Without ceiling speakers nothing is lifted: what is not taken out need not be put back.
    LiveChain chain(output.heights() ? o.strength : 0, o.oneBack);
    std::vector<int> speakers = output.map.own();
    if (output.objects) for (int c = 0; c < NOUT; ++c) speakers.push_back(c);
    SpeakerTest test(speakers, o.strength);
    const Pull pull = [&](float* const out[NOUT], int frames) { testing ? test.pull(out, frames) : chain.pull(out, frames); };
    std::atomic<bool> stop{false};
    std::string faultIn, faultOut;
    std::thread capture;
    if (from) capture = std::thread(captureLoop, from.Get(), std::ref(chain), std::ref(stop), std::ref(faultIn));
    std::thread render(renderLoop, std::ref(output), std::cref(pull), std::ref(stop), std::ref(faultOut));
    std::thread quit([&] {
        for (int ch; (ch = std::getchar()) != EOF && ch != 'q';) {}
        stop = true;
    });
    quit.detach();

    const auto began = GetTickCount64();
    while (!stop && (o.seconds <= 0 || (GetTickCount64() - began) < o.seconds * 1000)) {
        const auto s = chain.status();
        const char* place = testing ? test.place() : "";
        if (!place) break;  // every speaker has had its turn
        std::printf("{\"format\":\"%s\",\"spatial\":%s,\"heights\":%s,\"speaker\":\"%s\",\"bufferMs\":%.1f,\"latencyMs\":%.0f,\"ppm\":%.0f,\"gaps\":%lld,\"skips\":%lld,"
                    "\"centre\":%.2f,\"surround\":%.2f,\"back\":%.2f,\"top\":%.2f,\"inDb\":%.0f,\"heightsDb\":%.0f}\n",
                    output.name.c_str(), output.objects ? "true" : "false", output.heights() ? "true" : "false", place, s.bufferMs, s.latencyMs, s.correctionPpm,
                    s.gaps, s.skips, s.centre, s.surround, s.back, s.top, s.inDb, s.heightsDb);
        std::fflush(stdout);
        for (int i = 0; i < 5 && !stop; ++i) Sleep(100);
    }
    stop = true;
    if (capture.joinable()) capture.join();
    render.join();
    const std::string fault = !faultOut.empty() ? faultOut : faultIn;
    if (!fault.empty()) std::fprintf(stderr, "ERROR %s\n", fault.c_str());
    std::fflush(nullptr);
    ExitProcess(fault.empty() ? 0 : 1);  // the reader thread may still be waiting for input
}

// ---- simulated devices ------------------------------------------------------

// Runs the chain against two clocks that disagree, with uneven timing. A steady
// tone goes in. Any lost, doubled or late block shows up as a jump in the tone.
int driftTest(int minutes) {
    struct Case { double inPpm, outPpm, jitterMs; int outBlock; };  // Windows asks for 480 samples at a time, for DTS:X 512
    const Case cases[] = {{0, 0, 0, 480}, {120, -80, 4, 512}, {-250, 150, 4, 480}, {500, -500, 2, 512}};
    std::string lines[std::size(cases)];
    std::atomic<bool> good{true};
    auto run = [&](size_t which) {
        const Case& k = cases[which];
        unsigned seed = 1 + static_cast<unsigned>(which);
        auto rnd = [&] { return (seed = seed * 1664525 + 1013904223) / 4294967296.0; };
        LiveChain chain(1);
        const int block = k.outBlock;
        const double inStep = 0.010 / (1 + k.inPpm * 1e-6), outStep = block / (kRate * (1 + k.outPpm * 1e-6));
        double outAt = 0.005, phase = 0, worst = 0;
        std::vector<float> tone(480), out[NOUT];
        for (auto& v : out) v.assign(block, 0);
        const double w = 2 * 3.14159265358979323846 * 1000 / kRate;
        double y1 = 0, y2 = 0;
        long long inCount = 0, outCount = 0, faults = 0;
        double inDue = 0, outDue = outAt;
        while (outAt < minutes * 60) {
            if (inDue <= outDue) {
                for (float& v : tone) v = static_cast<float>(0.25 * std::sin(phase)), phase = std::fmod(phase + w, 6.283185307179586);
                const float* ch[NLIVE] = {tone.data()};
                chain.push(ch, 480);
                inDue = ++inCount * inStep + rnd() * k.jitterMs / 1000;
            } else {
                float* op[NOUT];
                for (int c = 0; c < NOUT; ++c) op[c] = out[c].data();
                chain.pull(op, block);
                // a pure tone obeys y[n] = 2cos(w) y[n-1] - y[n-2]
                if (outAt > 120)
                    for (int i = 0; i < block; ++i) {
                        const double y = out[oL][i], miss = std::fabs(y - 2 * std::cos(w) * y1 + y2);
                        worst = std::max(worst, miss);
                        faults += miss > 0.002;
                        y2 = y1, y1 = y;
                    }
                else
                    y2 = out[oL][block - 2], y1 = out[oL][block - 1];
                outAt = 0.005 + ++outCount * outStep;
                outDue = outAt + rnd() * k.jitterMs / 1000;
            }
        }
        const auto s = chain.status();
        const bool ok = faults == 0 && s.skips == 0 && std::fabs(s.bufferMs - s.targetMs) < 3;
        if (!ok) good = false;
        char t[400];
        std::snprintf(t, sizeof t, "{\"inPpm\":%.0f,\"outPpm\":%.0f,\"outBlock\":%d,\"minutes\":%d,\"faults\":%lld,\"worstJump\":%.6f,\"gaps\":%lld,\"skips\":%lld,"
                      "\"bufferMs\":%.2f,\"correctionPpm\":%.0f,\"latencyMs\":%.1f,\"ok\":%s}",
                      k.inPpm, k.outPpm, block, minutes, faults, worst, s.gaps, s.skips, s.bufferMs, s.correctionPpm, s.latencyMs, ok ? "true" : "false");
        lines[which] = t;
    };
    std::vector<std::thread> threads;
    for (size_t i = 0; i < std::size(cases); ++i) threads.emplace_back(run, i);
    for (auto& t : threads) t.join();
    std::string all;
    for (const auto& l : lines) all += (all.empty() ? "[" : ",") + l;
    std::printf("%s]\n", all.c_str());
    return good ? 0 : 1;
}

// What the live page reports in everyday situations, in simulated blocks of 10 ms.
int liveTest() {
    struct Sim {
        LiveChain chain;
        std::vector<float> tone = std::vector<float>(480), out[NOUT];
        double phase = 0, volume = 0.2;
        std::vector<float> half = std::vector<float>(480);
        bool ceiling = false, rear = false, sides = false, pair = false;
        explicit Sim(bool oneBack = false) : chain(1, oneBack) {
            for (auto& v : out) v.assign(480, 0);
        }
        void push(int blocks) {
            for (; blocks > 0; --blocks) {
                for (float& v : tone) v = static_cast<float>(volume * std::sin(phase)), phase += 0.04;
                for (int i = 0; i < 480; ++i) half[i] = tone[i] / 2;
                const float* ch[NLIVE] = {tone.data()};
                if (ceiling) ch[NIN] = tone.data();
                if (rear) ch[LB] = tone.data();
                if (pair) ch[RB] = half.data();
                if (sides) ch[LS] = tone.data();
                chain.push(ch, 480);
            }
        }
        void pull(int blocks) {
            float* op[NOUT];
            for (int c = 0; c < NOUT; ++c) op[c] = out[c].data();
            for (; blocks > 0; --blocks) chain.pull(op, 480);
        }
        void play(int blocks) {
            for (; blocks > 0; --blocks) push(1), pull(1);
        }
    };
    long long pauses, jumps, late, lost, opening;
    {
        Sim s;
        for (int k = 0; k < 3; ++k) s.play(500), s.pull(500);  // the player is paused for 5 s, three times
        s.play(500);
        pauses = s.chain.status().gaps + s.chain.status().skips;
    }
    {
        Sim s;
        for (int stop = 2; stop < 40; stop += 3) {  // the player jumps in the film: silence for 390 ms, nothing for a moment, sound again
            s.volume = 0.2, s.play(100);
            s.volume = 0, s.play(39);
            s.pull(stop);
        }
        s.volume = 0.2, s.play(100);
        jumps = s.chain.status().gaps + s.chain.status().skips;
    }
    {
        Sim s;
        for (int k = 0; k < 3; ++k) s.play(500), s.pull(10), s.push(10);  // nothing for 100 ms, then all at once
        s.play(500);
        late = s.chain.status().gaps;
    }
    {
        Sim s;
        for (int k = 0; k < 3; ++k) s.play(500), s.pull(10);  // 100 ms are lost
        s.play(500);
        lost = s.chain.status().gaps;
    }
    {
        Sim s;
        s.push(100);  // the output opens 1 s after the game started to play
        s.play(500);
        opening = s.chain.status().gaps + s.chain.status().skips;
    }
    Sim own;  // a 7.1.4 source: the same tone in front left and in its own ceiling channel
    own.ceiling = true;
    own.play(1000);
    double apart = 0, elsewhere = 0, level = 0;
    for (int n = 0; n < 100; ++n) {
        own.play(1);
        for (int i = 0; i < 480; ++i) {
            apart = std::max(apart, std::fabs(double(own.out[oL][i]) - own.out[oTFL][i]));
            level = std::max(level, std::fabs(double(own.out[oTFL][i])));
            for (int c : {oTFR, oTRL, oTRR}) elsewhere = std::max(elsewhere, std::fabs(double(own.out[c][i])));
        }
    }
    // The surrounds of a 5.1 film, first on the back pair of a 7.1 device only, then on both pairs.
    Sim film;
    film.rear = true;
    film.play(800);
    auto loudest = [&](int c) { return *std::max_element(film.out[c].begin(), film.out[c].end()); };
    const double sideAlone = loudest(oLS), backAlone = loudest(oLB), sum = sideAlone + backAlone, as51 = film.chain.status().back;
    film.sides = true;
    film.play(100);
    const double sideBoth = loudest(oLS), backBoth = loudest(oLB), as71 = film.chain.status().back;

    // A film with a single back channel: 4.0 has nothing on the sides, 6.1 does. Then somebody
    // chooses a track with two back channels in the player, and after a while the first one again.
    std::string oneBack;
    auto listen = [&](const Sim& s) {
        double top[NOUT];
        for (int c = 0; c < NOUT; ++c) top[c] = *std::max_element(s.out[c].begin(), s.out[c].end());
        char t[160];
        std::snprintf(t, sizeof t, "%s{\"sides\":[%.4f,%.4f],\"backs\":[%.4f,%.4f]}", oneBack.empty() ? "" : ",", top[oLS], top[oRS], top[oLB], top[oRB]);
        oneBack += t;
    };
    Sim four(true), six(true);
    four.rear = six.rear = six.sides = true;
    four.play(800), listen(four);
    six.play(800), listen(six);
    six.pair = true, six.play(100), listen(six);
    six.pair = false, six.play(500), listen(six);
    std::vector<float> lone(480);  // one broken sample on the right does not mean that there is a pair
    lone[100] = HUGE_VALF;
    const float* hit[NLIVE] = {six.tone.data()};
    hit[LS] = hit[LB] = six.tone.data(), hit[RB] = lone.data();
    six.chain.push(hit, 480), six.pull(1), six.play(50), listen(six);

    // Now and then another program plays something that is no sound at all. The rest goes on, and nothing gets louder than full scale.
    double loudestOfAll = 0;
    Sim odd;
    odd.play(100);
    for (float nonsense : {std::nanf(""), HUGE_VALF, -3e38f, 1e19f, 1e10f, 1000.0f}) {
        std::vector<float> bad(480, nonsense);
        const float* ch[NLIVE] = {bad.data(), nullptr, bad.data(), nullptr, bad.data()};
        for (int k = 0; k < 100; ++k) {
            if (k == 50) odd.chain.push(ch, 480), odd.pull(1);
            else odd.play(1);
            for (const auto& v : odd.out)
                for (float x : v) loudestOfAll = std::isfinite(x) ? std::max(loudestOfAll, std::fabs(double(x))) : 1e9;
        }
    }
    odd.play(100);
    const double afterwards = *std::max_element(odd.out[oL].begin(), odd.out[oL].end()), saidDb = odd.chain.status().inDb;

    // Sound that nobody can hear, in a thread of its own as in live mode: it has to arrive as zero. bit_cast, because this thread would make it zero by itself.
    long long tiny = 0;
    std::thread([&] {
        Sim s;
        const std::vector<float> least(480, std::bit_cast<float>(70000u));  // 1e-40
        const float* ch[NLIVE];
        for (auto& p : ch) p = least.data();
        for (int k = 0; k < 100; ++k) {
            s.chain.push(ch, 480), s.pull(1);
            for (const auto& v : s.out)
                for (float x : v) tiny += (std::bit_cast<unsigned>(x) & 0x7fffffff) != 0;
        }
        tiny += _MM_GET_DENORMALS_ZERO_MODE() != _MM_DENORMALS_ZERO_ON;
    }).join();

    // What each channel of a device without spatial sound gets when the twelve channels hold 1, 2, 4, 8, ...
    std::string plain;
    const std::pair<unsigned, int> devices[] = {{KSAUDIO_SPEAKER_7POINT1_SURROUND, 8}, {KSAUDIO_SPEAKER_5POINT1_SURROUND, 6}, {KSAUDIO_SPEAKER_5POINT1, 6},
                                                {KSAUDIO_SPEAKER_7POINT1_SURROUND | SPEAKER_TOP_FRONT_LEFT | SPEAKER_TOP_FRONT_RIGHT | SPEAKER_TOP_BACK_LEFT | SPEAKER_TOP_BACK_RIGHT, 12},
                                                {KSAUDIO_SPEAKER_5POINT1_SURROUND | SPEAKER_TOP_FRONT_LEFT | SPEAKER_TOP_FRONT_RIGHT, 8},
                                                {KSAUDIO_SPEAKER_QUAD, 4}, {KSAUDIO_SPEAKER_STEREO, 2}, {KSAUDIO_SPEAKER_MONO, 1}, {KSAUDIO_SPEAKER_STEREO, 4}};
    for (const auto& [mask, channels] : devices) {
        const PlainMap map(mask, channels);
        float in[NOUT], out[NOUT];
        const float* ip[NOUT];
        for (int c = 0; c < NOUT; ++c) in[c] = static_cast<float>(1 << c), ip[c] = &in[c];
        map.mix(ip, out, 1);
        plain += std::string(plain.empty() ? "" : ",") + "{\"heights\":" + (map.heights ? "true" : "false") + ",\"gets\":[";
        for (int c = 0; c < channels; ++c) plain += (c ? "," : "") + std::to_string(out[c]);
        plain += "],\"test\":[";
        SpeakerTest test(map.own(), 0);
        for (std::string last; const char* place = test.place();) {
            if (last != place) plain += (last.empty() ? "\"" : ",\"") + std::string(place) + "\"", last = place;
            float* op[NOUT];
            for (auto& p : op) p = out;
            test.pull(op, 1);
        }
        plain += "]}";
    }

    // The speaker test with all twelve: which channel sounds while which place is named, and how loud.
    std::string round;
    std::vector<int> all;
    for (int c = 0; c < NOUT; ++c) all.push_back(c);
    SpeakerTest test(all, 1);
    std::vector<float> noise[NOUT];
    for (auto& v : noise) v.assign(512, 0);
    std::string named;
    double sum2[NOUT] = {}, peak = 0;
    long long heard = 0;
    auto close = [&] {
        for (int c = 0; c < NOUT; ++c)
            if (sum2[c] > 0) round += std::string(round.empty() ? "" : ",") + "{\"place\":\"" + named + "\",\"channel\":" + std::to_string(c) + ",\"db\":" + std::to_string(10 * std::log10(sum2[c] / heard)) + "}";
        std::fill_n(sum2, NOUT, 0.0);
        heard = 0;
    };
    for (const char* place; (place = test.place());) {
        if (named != place) close(), named = place;
        float* op[NOUT];
        for (int c = 0; c < NOUT; ++c) op[c] = noise[c].data();
        test.pull(op, 480);
        bool any = false;
        for (int c = 0; c < NOUT; ++c)
            for (int i = 0; i < 480; ++i) sum2[c] += double(op[c][i]) * op[c][i], peak = std::max(peak, std::fabs(double(op[c][i]))), any |= op[c][i] != 0;
        heard += any ? 480 : 0;
    }
    close();
    // two entries of the list of formats that Windows offers for a device, as it writes them down
    auto entry = [](const wchar_t* name, const GUID& id) {
        std::string e(834, '\0');
        std::memcpy(e.data(), name, wcslen(name) * sizeof *name);
        std::memcpy(e.data() + 768, &id, sizeof id);
        return e;
    };
    const auto atmosOnly = entry(L"Dolby Atmos for Home Theater", {0xa289735d, 0xfa3e, 0x4e35, {0x9d, 0x7d, 0xb6, 0xf8, 0x96, 0xac, 0xb2, 0xe7}});
    const auto withDtsX = entry(L"DTS:X for home theater", {0x10201b4a, 0x3322, 0x4967, {0xbf, 0x40, 0x2c, 0xaa, 0x9b, 0xaf, 0xca, 0x44}});
    std::printf("{\"pauses\":%lld,\"jumps\":%lld,\"lateStalls\":%lld,\"lostStalls\":%lld,\"opening\":%lld,\"ownCeiling\":%.2f,\"level\":%.4f,\"apart\":%.6f,\"elsewhere\":%.6f,"
                "\"rear\":{\"side\":%.4f,\"back\":%.4f,\"sum\":%.4f,\"as71\":%.2f},\"both\":{\"side\":%.4f,\"back\":%.4f,\"as71\":%.2f},\"oneBack\":[%s],\"odd\":{\"loudest\":%.4f,\"afterwards\":%.4f,\"inDb\":%.0f,\"tiny\":%lld},\"plain\":[%s],"
                "\"round\":[%s],\"noisePeak\":%.4f,\"formats\":[%s],\"dtsx\":[\"%s\",\"%s\",\"%s\"]}\n",
                pauses, jumps, late, lost, opening, own.chain.status().top, level, apart, elsewhere, sideAlone, backAlone, sum, as51, sideBoth, backBoth, as71, oneBack.c_str(), loudestOfAll, afterwards, saidDb, tiny, plain.c_str(),
                round.c_str(), peak, spatialFormatNames().c_str(), offersDtsX({}, L"").c_str(), offersDtsX({atmosOnly}, L"").c_str(), offersDtsX({atmosOnly, withDtsX}, L"").c_str());
    return 0;
}

}  // namespace oh
