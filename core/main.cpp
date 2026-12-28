// overhead-core: the engine as a command-line program. The app feeds it decoded
// audio through a pipe, so a fault here can never take the app down with it.
//
//   scan   --have L,R,C,LFE,Ls,Rs                    < 32-bit float, interleaved
//   upmix  --have ... --out NAME.atmos [--silent Ls,Rs] [--leave BYTES]    < the same
//   prove  NAME.atmos                                < the 7.1 sound of a DTS:X track, 32-bit whole numbers, in FFmpeg's order
//   align  REFERENCE TEST                            two mono 32-bit float files
//   ready                                            does nothing: the app sees that this program runs on this PC
//   devices | live ... | drift-test | live-test      see live.cpp
#include <fcntl.h>
#include <io.h>
#include <windows.h>
#include <xmmintrin.h>
#include <pmmintrin.h>

#include <algorithm>
#include <cmath>
#include <cstdio>
#include <filesystem>
#include <map>
#include <memory>
#include <stdexcept>
#include <string>
#include <vector>

#include "engine.h"
#include "live.h"
#include "master.h"

using namespace oh;

namespace {

const char* kInNames[NIN] = {"L", "R", "C", "LFE", "Ls", "Rs", "Lb", "Rb"};
const char* kOutNames[NOUT] = {"L", "R", "C", "LFE", "Ls", "Rs", "Lrs", "Rrs", "Lfh", "Rfh", "Lrh", "Rrh"};
constexpr int kRate = 48000;
// In a DTS:X track, 7.1 equipment finds each ceiling channel in the corner below it, 3 dB down.
constexpr struct { Out below, above; } kCorners[] = {{oL, oTFL}, {oR, oTFR}, {oLB, oTRL}, {oRB, oTRR}};
constexpr double kFold = 23170 / 32768.0;
constexpr float kSilentPeak = 5.0e-4f;  // -66 dBFS: a channel that never passes this carries no sound

struct Args {
    std::map<std::wstring, std::wstring> opt;
    std::vector<std::wstring> rest;
    bool has(const wchar_t* k) const { return opt.count(k) > 0; }
    std::wstring get(const wchar_t* k, const wchar_t* fallback = L"") const {
        auto it = opt.find(k);
        return it == opt.end() ? fallback : it->second;
    }
};

Args parse(int argc, wchar_t** argv) {
    Args a;
    for (int i = 2; i < argc; ++i) {
        const std::wstring s = argv[i];
        if (s.rfind(L"--", 0) != 0) a.rest.push_back(s);
        else if (i + 1 < argc && std::wstring(argv[i + 1]).rfind(L"--", 0) != 0) a.opt[s.substr(2)] = argv[++i];
        else a.opt[s.substr(2)] = L"";
    }
    return a;
}

std::vector<int> slots(const std::wstring& list) {
    std::vector<int> out;
    size_t from = 0;
    while (from < list.size()) {
        size_t to = list.find(L',', from);
        if (to == std::wstring::npos) to = list.size();
        std::string name;
        for (size_t i = from; i < to; ++i) name += static_cast<char>(list[i]);
        const auto it = std::find_if(kInNames, kInNames + NIN, [&](const char* n) { return name == n; });
        if (it == kInNames + NIN) throw std::runtime_error("unknown channel name: " + name);
        out.push_back(static_cast<int>(it - kInNames));
        from = to + 1;
    }
    return out;
}

float dbOf(double meanSquare) { return static_cast<float>(10 * std::log10(meanSquare + 1e-20)); }

// Reads interleaved floats from standard input into separate channels.
class Reader {
public:
    explicit Reader(std::vector<int> have) : have_(std::move(have)) {
        if (have_.empty()) throw std::runtime_error("--have is missing");
        _setmode(_fileno(stdin), _O_BINARY);
        setvbuf(stdin, nullptr, _IOFBF, 1 << 20);
    }
    // Returns the frames read. Missing frames at the end are filled with zeros.
    int read(std::vector<float> (&ch)[NIN], int frames) {
        const int width = static_cast<int>(have_.size());
        buf_.resize(static_cast<size_t>(frames) * width);
        const size_t bytes = std::fread(buf_.data(), 1, buf_.size() * sizeof(float), stdin);
        // One stray byte would turn everything after it into noise.
        if (bytes % (sizeof(float) * width)) throw std::runtime_error("the sound arrived damaged (it does not end on a whole sample)");
        const int got = static_cast<int>(bytes / (sizeof(float) * width));
        for (int c = 0; c < width; ++c) {
            auto& to = ch[have_[c]];
            to.assign(frames, 0);
            for (int i = 0; i < got; ++i) {
                const float v = buf_[static_cast<size_t>(i) * width + c];
                to[i] = plausible(v);
                broken_ += to[i] != v;
            }
        }
        return got;
    }
    long long broken() const { return broken_; }
    const std::vector<int>& have() const { return have_; }

private:
    std::vector<int> have_;
    std::vector<float> buf_;
    long long broken_ = 0;
};

// ---- scan: which channels really carry sound --------------------------------

int scan(const Args& a) {
    Reader in(slots(a.get(L"have")));
    std::vector<float> ch[NIN];
    double power[NIN] = {}, lr = 0;
    float peak[NIN] = {};
    long long frames = 0, over = 0;
    for (int got; (got = in.read(ch, 8192)) > 0; frames += got)
        for (int c : in.have()) {
            for (int i = 0; i < got; ++i) {
                const float v = ch[c][i];
                power[c] += double(v) * v;
                peak[c] = std::max(peak[c], std::fabs(v));
                over += std::fabs(v) > 1.0f;
            }
            if (c == R && !ch[L].empty())
                for (int i = 0; i < got; ++i) lr += double(ch[L][i]) * ch[R][i];
        }
    std::string silent, levels;
    for (int c : in.have()) {
        char t[96];
        std::snprintf(t, sizeof t, "%s\"%s\":{\"rms\":%.1f,\"peak\":%.1f}", levels.empty() ? "" : ",", kInNames[c],
                      dbOf(power[c] / std::max(1LL, frames)), dbOf(double(peak[c]) * peak[c]));
        levels += t;
        if (peak[c] < kSilentPeak) silent += (silent.empty() ? "" : ",") + std::string(kInNames[c]);
    }
    std::printf("{\"frames\":%lld,\"silent\":\"%s\",\"lrCorrelation\":%.3f,\"overs\":%lld,\"broken\":%lld,\"levels\":{%s}}\n",
                frames, silent.c_str(), lr / (std::sqrt(power[L] * power[R]) + 1e-20), over, in.broken(), levels.c_str());
    return 0;
}

// ---- upmix ------------------------------------------------------------------

int upmix(const Args& a) {
    Reader in(slots(a.get(L"have")));
    bool sounding[NIN] = {};
    for (int c : in.have()) sounding[c] = true;
    for (int c : slots(a.get(L"silent"))) sounding[c] = false;
    const std::wstring path = a.get(L"out");
    if (path.empty()) throw std::runtime_error("--out is missing");
    // A film can hold many times the sound that it says. Then this stops while there is still room on the drive for others.
    const auto folder = std::filesystem::absolute(path).parent_path();
    const unsigned long long leave = std::stoull(a.get(L"leave", L"1073741824"));

    EngineConfig cfg;
    cfg.strength = std::clamp(std::stof(a.get(L"strength", L"1")), 0.0f, 1.5f);
    if (a.has(L"fft")) cfg.fft = std::stoi(a.get(L"fft"));

    // Sound in one front channel only is a mono recording on one track.
    const bool rear = sounding[LS] || sounding[RS] || sounding[LB] || sounding[RB];
    int soloFront = -1;
    if (!sounding[C] && !rear && sounding[L] != sounding[R]) soloFront = sounding[L] ? L : R;

    // An empty centre beside real surrounds is how the film was mixed. It stays empty.
    Presence p;
    p.centre = sounding[C] || rear || soloFront >= 0 ? 1.0f : 0.0f;
    p.surround = rear ? 1.0f : 0.0f;
    p.back = sounding[LB] || sounding[RB] ? 1.0f : 0.0f;
    const bool mono = (sounding[C] && !sounding[L] && !sounding[R] && !rear) || soloFront >= 0;
    p.mono = mono ? 1.0f : 0.0f;
    // Two equal channels at full scale make a centre of +3 dBFS. Leave room.
    const float gain = p.centre > 0 ? 1.0f : 0.70710678f;

    Engine engine(cfg);
    engine.setPresence(p);
    Limiter limiter(NOUT, kRate);
    // Held here, the sums in the corners never make the encoder turn the sound down, which it does in steps of 85 ms.
    for (const auto& c : kCorners) limiter.holdSum(c.below, c.above, static_cast<float>(kFold));
    const int hop = engine.hop();
    int skip = engine.latency() + limiter.latency();

    std::unique_ptr<MasterWriter> master;
    FILE* raw = nullptr;
    if (a.has(L"raw")) {
        if (_wfopen_s(&raw, path.c_str(), L"wb") || !raw) throw std::runtime_error("cannot create the output file");
    } else {
        master = std::make_unique<MasterWriter>(path, kRate);
    }

    std::vector<float> ch[NIN], out[NOUT];
    for (auto& v : out) v.assign(hop, 0);
    std::vector<float> want[2];  // what each side of the room must add up to, delayed like the output
    for (auto& v : want) v.assign(engine.latency(), 0);
    double error = 0, total = 0, power[NOUT] = {};
    long long framesIn = 0, framesOut = 0, nextReport = 0;
    bool ended = false;

    while (!ended || framesOut < framesIn) {
        int got = 0;
        if (!ended) {
            got = in.read(ch, hop);
            ended = got < hop;
            framesIn += got;
        } else {
            for (int c : in.have()) ch[c].assign(hop, 0);
        }
        if (framesIn == 0) throw std::runtime_error("no audio arrived");
        if (soloFront >= 0) {
            ch[C] = ch[soloFront];
            ch[L].assign(hop, 0);
            ch[R].assign(hop, 0);
        }
        if (gain != 1.0f)
            for (int c : in.have())
                for (float& v : ch[c]) v *= gain;

        const float* ip[NIN];
        float* op[NOUT];
        for (int c = 0; c < NIN; ++c) ip[c] = ch[c].empty() ? nullptr : ch[c].data();
        for (int c = 0; c < NOUT; ++c) op[c] = out[c].data();
        engine.process(ip, op);

        // Self-check on every file with surrounds: left and right side of the
        // room must still add up to what went in.
        if (p.centre > 0 && p.surround > 0)
            for (int s = 0; s < 2; ++s) {
                auto& w = want[s];
                const size_t base = w.size();
                w.resize(base + hop, 0);
                for (int c : {L, LS, LB})
                    if (ip[c + s])
                        for (int i = 0; i < hop; ++i) w[base + i] += ip[c + s][i];
                for (int i = 0; i < hop; ++i) {
                    const double sum = double(op[oL + s][i]) + op[oLS + s][i] + op[oLB + s][i] + op[oTFL + s][i] + op[oTRL + s][i];
                    error += (sum - w[i]) * (sum - w[i]);
                    total += double(w[i]) * w[i];
                }
                w.erase(w.begin(), w.begin() + hop);
            }

        limiter.process(op, hop);
        const int drop = std::min(skip, hop);
        skip -= drop;
        const int n = static_cast<int>(std::min<long long>(hop - drop, framesIn - framesOut));
        if (n > 0) {
            for (int c = 0; c < NOUT; ++c) {
                op[c] += drop;
                for (int i = 0; i < n; ++i) power[c] += double(op[c][i]) * op[c][i];
            }
            if (master) master->write(op, n);
            else
                for (int i = 0; i < n; ++i)
                    for (int c = 0; c < NOUT; ++c)
                        if (std::fwrite(&op[c][i], 4, 1, raw) != 1) throw std::runtime_error("the disk is full or not writable");
            framesOut += n;
        }
        if (framesOut >= nextReport) {
            ULARGE_INTEGER left;
            if (GetDiskFreeSpaceExW(folder.c_str(), &left, nullptr, nullptr) && left.QuadPart < leave) throw std::runtime_error("the drive is nearly full");
            std::fprintf(stderr, "P %lld\n", framesOut);
            std::fflush(stderr);
            nextReport = framesOut + kRate * 10;
        }
    }
    if (master) master->close();
    if (raw) std::fclose(raw);

    double top = 0, bed = 0;
    std::string levels;
    for (int c = 0; c < NOUT; ++c) {
        char t[64];
        std::snprintf(t, sizeof t, "%s\"%s\":%.1f", c ? "," : "", kOutNames[c], dbOf(power[c] / std::max(1LL, framesOut)));
        levels += t;
        (c >= oTFL ? top : bed) += c == oLFE ? 0 : power[c];
    }
    const char* kind = mono ? "mono" : p.surround > 0 ? (p.back > 0 ? "7.1" : "5.1") : (p.centre > 0 ? "3.0" : "stereo");
    std::printf("{\"frames\":%lld,\"kind\":\"%s\",\"gainDb\":%.2f,\"checked\":%s,\"foldErrorDb\":%.1f,\"heightsUnderBedDb\":%.1f,"
                "\"limitedMs\":%.0f,\"deepestLimitDb\":%.2f,\"broken\":%lld,\"rms\":{%s}}\n",
                framesOut, kind, 20 * std::log10(gain), total > 0 ? "true" : "false", dbOf(error / (total + 1e-20)),
                dbOf(top / (bed + 1e-20)), limiter.limitedSamples() * 1000.0 / kRate, 20 * std::log10(limiter.lowestGain()),
                in.broken(), levels.c_str());
    return 0;
}

// ---- prove: does a finished DTS:X track hold the sound of its master? ----------

// The track is lossless. So every sample of its 7.1 sound must be the master's, with the ceiling channels in their corners.
int prove(const Args& a) {
    if (a.rest.size() != 1) throw std::runtime_error("prove needs a master");
    FILE* f = nullptr;
    if (_wfopen_s(&f, (a.rest[0] + L".audio").c_str(), L"rb") || !f) throw std::runtime_error("cannot open the master");
    setvbuf(f, nullptr, _IOFBF, 1 << 20);
    constexpr int kHead = 68, kFrame = NOUT * 3, kWidth = 8, kBlock = 1 << 14;  // as MasterWriter writes it
    char head[kHead];
    _fseeki64(f, 0, SEEK_END);
    const long long size = _ftelli64(f), frames = (size - kHead) / kFrame;
    _fseeki64(f, 0, SEEK_SET);
    if (size <= kHead || (size - kHead) % kFrame || std::fread(head, 1, kHead, f) != kHead || std::string(head, 4) != "caff") throw std::runtime_error("the master is damaged");

    constexpr Out kFrom[kWidth] = {oL, oR, oC, oLFE, oLB, oRB, oLS, oRS};  // FFmpeg's order: FL FR FC LFE BL BR SL SR
    int above[kWidth];
    for (int c = 0; c < kWidth; ++c) {
        above[c] = -1;
        for (const auto& k : kCorners)
            if (k.below == kFrom[c]) above[c] = k.above;
    }
    _setmode(_fileno(stdin), _O_BINARY);
    setvbuf(stdin, nullptr, _IOFBF, 1 << 20);
    std::vector<int32_t> track(static_cast<size_t>(kBlock) * kWidth);
    std::vector<unsigned char> master(static_cast<size_t>(kBlock) * kFrame);
    const auto sample = [&](int i, int c) {
        const unsigned char* p = &master[(static_cast<size_t>(i) * NOUT + c) * 3];
        return static_cast<int32_t>(uint32_t(p[0]) << 8 | uint32_t(p[1]) << 16 | uint32_t(p[2]) << 24) >> 8;
    };
    long long at = 0, compared = 0, wrong = 0, first = -1, nextReport = 0;
    double largest = 0;
    for (;;) {
        const int got = static_cast<int>(std::fread(track.data(), sizeof(int32_t) * kWidth, kBlock, stdin));
        if (!got) break;
        const int have = static_cast<int>(std::fread(master.data(), kFrame, got, f));
        for (int i = 0; i < have; ++i)
            for (int c = 0; c < kWidth; ++c) {
                double want = sample(i, kFrom[c]);
                if (above[c] >= 0) want += kFold * sample(i, above[c]);
                const double off = std::fabs(track[static_cast<size_t>(i) * kWidth + c] / 256.0 - want);
                largest = std::max(largest, off);
                if (off > 1.01) {  // the sum of two channels is rounded once more
                    ++wrong;
                    if (first < 0) first = at + i;
                }
            }
        at += got;
        compared += have;
        if (at >= nextReport) {
            std::fprintf(stderr, "P %lld\n", at);
            std::fflush(stderr);
            nextReport = at + kRate * 10;
        }
    }
    const bool bad = std::ferror(f) != 0;
    std::fclose(f);
    if (bad) throw std::runtime_error("the master cannot be read to its end");
    std::printf("{\"frames\":%lld,\"track\":%lld,\"compared\":%lld,\"wrong\":%lld,\"largest\":%.2f,\"firstAt\":%.3f}\n", frames, at, compared, wrong, largest,
                first < 0 ? -1.0 : first / double(kRate));
    return 0;
}

// ---- align: how late is one recording against another ------------------------

std::vector<float> load(const std::wstring& path) {
    FILE* f = nullptr;
    if (_wfopen_s(&f, path.c_str(), L"rb") || !f) throw std::runtime_error("cannot open a file to compare");
    std::vector<float> v;
    std::vector<float> part(1 << 16);
    for (size_t n; (n = std::fread(part.data(), 4, part.size(), f)) > 0;) v.insert(v.end(), part.begin(), part.begin() + n);
    std::fclose(f);
    for (float& x : v)
        if (!std::isfinite(x)) x = 0;
    return v;
}

int align(const Args& a) {
    if (a.rest.size() != 2) throw std::runtime_error("align needs two files");
    std::vector<float> ref = load(a.rest[0]), test = load(a.rest[1]);
    if (ref.empty() || test.empty()) throw std::runtime_error("nothing to compare");
    int n = 1;
    while (static_cast<size_t>(n) < ref.size() + test.size()) n *= 2;
    double er = 0, et = 0;
    for (float v : ref) er += double(v) * v;
    for (float v : test) et += double(v) * v;
    const double first = 10 * std::log10(er / ref.size() + 1e-20), second = 10 * std::log10(et / test.size() + 1e-20);
    // Equally loud, or the rounding errors of the louder one would hide the quieter one. Silence stays silence and matches nothing.
    for (float& v : ref) v *= float(1 / std::sqrt(er + 1e-30));
    for (float& v : test) v *= float(1 / std::sqrt(et + 1e-30));
    ref.resize(n, 0);
    test.resize(n, 0);
    Fft fft(n);
    fft.forward(ref.data(), test.data());  // both real signals in one transform
    std::vector<float> re(n), im(n);
    for (int k = 0; k < n; ++k) {
        const int m = (n - k) & (n - 1);
        const float ar = 0.5f * (ref[k] + ref[m]), ai = 0.5f * (test[k] - test[m]);
        const float br = 0.5f * (test[k] + test[m]), bi = 0.5f * (ref[m] - ref[k]);
        re[k] = ar * br + ai * bi;  // conj(A) * B
        im[k] = ar * bi - ai * br;
    }
    fft.inverse(re.data(), im.data());
    int best = 0;
    for (int k = 1; k < n; ++k)
        if (std::fabs(re[k]) > std::fabs(re[best])) best = k;
    const double match = er > 0 && et > 0 ? re[best] / double(n) : 0;
    const int offset = best > n / 2 ? best - n : best;
    std::printf("{\"lateBySamples\":%d,\"lateByMs\":%.3f,\"match\":%.4f,\"firstDb\":%.1f,\"secondDb\":%.1f}\n", offset, offset * 1000.0 / kRate, match, first, second);
    return 0;
}

}  // namespace

// The sound engine is compiled for AVX2. On a processor without it, the first sound would end this program without a word.
static bool processorFits() {
    int r[4];
    __cpuid(r, 0);
    if (r[0] < 7) return false;
    __cpuid(r, 1);
    const int needed = 1 << 12 | 1 << 27 | 1 << 28;  // FMA, OSXSAVE and AVX
    if ((r[2] & needed) != needed || (_xgetbv(0) & 6) != 6) return false;  // Windows has to keep the large registers as well
    __cpuidex(r, 7, 0);
    return (r[1] & 1 << 5) != 0;
}

int wmain(int argc, wchar_t** argv) {
    if (!processorFits()) {
        std::fputs("ERROR this processor is too old for Overhead: it does not know AVX2\n", stderr);
        return 1;
    }
    _MM_SET_FLUSH_ZERO_MODE(_MM_FLUSH_ZERO_ON);
    _MM_SET_DENORMALS_ZERO_MODE(_MM_DENORMALS_ZERO_ON);
    SetConsoleOutputCP(CP_UTF8);
    const std::wstring cmd = argc > 1 ? argv[1] : L"";
    try {
        const Args a = parse(argc, argv);
        if (cmd == L"ready") return 0;  // that this program runs at all is what the app wants to know
        if (cmd == L"scan") return scan(a);
        if (cmd == L"upmix") return upmix(a);
        if (cmd == L"prove") return prove(a);
        if (cmd == L"align") return align(a);
        if (cmd == L"devices") return listDevices(a.rest);
        if (cmd == L"live") {
            LiveOptions o;
            o.from = a.get(L"from");
            o.to = a.get(L"to");
            o.strength = std::stof(a.get(L"strength", L"1"));
            o.seconds = std::stod(a.get(L"seconds", L"0"));
            o.oneBack = a.get(L"one-back") == L"yes";
            return runLive(o);
        }
        if (cmd == L"drift-test") return driftTest(std::stoi(a.get(L"minutes", L"8")));
        if (cmd == L"live-test") return liveTest();
        std::fprintf(stderr, "overhead-core scan|upmix|prove|align|devices|live\n");
        return 2;
    } catch (const std::exception& e) {
        std::fprintf(stderr, "ERROR %s\n", e.what());
        return 1;
    }
}
