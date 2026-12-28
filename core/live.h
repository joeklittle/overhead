// Live mode: take what a game or player sends to one Windows sound device,
// upmix it, and play it on another device: through the spatial sound format that
// is switched on there, or as plain channels if there is none.
#pragma once
#include <atomic>
#include <cmath>
#include <memory>
#include <string>
#include <vector>

#include "engine.h"

namespace oh {

struct LiveOptions {
    std::wstring from;   // endpoint id to listen to, or "test": noise on one speaker after the other
    std::wstring to;     // endpoint id to play on
    float strength = 1;  // of the ceiling sound; in the speaker test how loud the noise is
    double seconds = 0;  // 0: until standard input closes or a "q" arrives
    bool oneBack = false;  // a film with a single back channel, which the player sends to the back left alone
};

int listDevices(const std::vector<std::wstring>& also);
int runLive(const LiveOptions& options);
int driftTest(int minutes);
int liveTest();

// A source device can have ceiling channels of its own (7.1.4). They follow the
// engine's eight inputs: front left and right, rear left and right.
constexpr int NLIVE = NIN + 4;

// A sample from outside, or silence in place of nonsense: no real sound is louder than +24 dBFS, and NaN fails this as well.
// Not for engine.cpp, whose fast arithmetic takes it for granted that there is no NaN.
inline float plausible(float v) { return std::fabs(v) <= 16.0f ? v : 0.0f; }

// How the twelve channels reach a device without spatial sound: each channel of
// the device is the sum of what belongs there. The mask is Windows' channel mask.
struct PlainMap {
    struct Part { int from; float gain; };
    std::vector<std::vector<Part>> channel;  // one list for each channel of the device
    bool heights = false;                    // the device has ceiling speakers of its own

    PlainMap() = default;
    PlainMap(unsigned mask, int channels);
    void mix(const float* const in[NOUT], float* out, int frames) const;  // out is interleaved
    std::vector<int> own() const;  // which of the twelve have a speaker of their own there
};

// Plays noise on one speaker after the other and names the place it should come
// from, so that anybody can hear which speakers work, above all on the ceiling.
class SpeakerTest {
public:
    SpeakerTest(const std::vector<int>& speakers, float gain);
    void pull(float* const out[NOUT], int frames);  // from the render thread
    const char* place() const;                      // null when all have had their turn

private:
    std::vector<int> turns_;
    float gain_, pink_[3] = {};
    unsigned seed_ = 1;
    std::atomic<long long> at_{0};
};

// Everything between the two sound devices, without any Windows calls, so it
// can be tested with a simulated clock. push() and pull() may run on two
// different threads.
class LiveChain {
public:
    explicit LiveChain(float strength, bool oneBack = false);
    ~LiveChain();

    void push(const float* const ch[NLIVE], int frames);  // from the capture thread
    void pull(float* const out[NOUT], int frames);        // from the render thread

    struct Status {
        double bufferMs, targetMs, correctionPpm, latencyMs;
        long long gaps, skips;   // audible faults: ran dry while sound was playing, or fell behind
        float centre, surround, back, top;
        float inDb, heightsDb;
    };
    Status status() const;

private:
    struct Ring;
    void makeHop();
    void watchSource(const float* const ch[NLIVE], int frames);

    const bool oneBack_;                // the film has a single back channel. The next two belong to push().
    float spread_ = 1;                  // 1: it plays from both sides; 0: the pair is a real one
    long long alone_ = 1LL << 40;       // samples since the right one of the pair last had sound, without silence
    Engine engine_;
    Limiter limiter_;
    std::unique_ptr<Ring> ring_;

    std::vector<float> kernel_;         // windowed sinc, one row per sub-sample position
    double at_ = 0;                     // read position between two input frames
    double level_ = 0, integral_ = 0, ratio_ = 1;
    bool filling_ = true, ranDry_ = false, brokeOff_ = false;
    long long dry_ = 0;                 // samples since the buffer ran dry
    size_t dryAt_ = 0;                  // how much had arrived by then

    std::vector<float> hopIn_[NLIVE], hopOut_[NOUT], queue_[NOUT];
    std::vector<float> own_[NLIVE - NIN];  // the source's own ceiling, waiting for the engine
    int queued_ = 0;

    Presence now_, want_;
    double sinceFront_ = 1e9, sinceCentre_ = 0, sinceSide_ = 0, sinceBack_ = 0, sinceTop_ = 0, sinceOwn_ = 0;
    bool seenCentre_ = false, seenSide_ = false, seenBack_ = false, seenTop_ = false, seenOwn_ = false;
    float wantOwn_ = 1, sidesOwn_ = 1;     // 1: the side pair has sound of its own; 0: its sound comes on the back pair

    std::atomic<double> sBuffer_{0}, sPpm_{0};
    std::atomic<long long> gaps_{0}, skips_{0};
    std::atomic<float> sIn_{-120}, sTop_{-120}, sC_{1}, sS_{1}, sB_{1}, sOwn_{0};
};

}  // namespace oh
