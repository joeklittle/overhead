// Overhead upmix engine: mono, stereo, 5.1 or 7.1 in, 7.1.4 out.
//
// Rules the engine keeps, all checked by tests/test_engine.py:
//   1. Extraction, not addition. Whatever goes to a height, side or back
//      speaker is taken out of the channel it came from. For 5.1 and 7.1
//      sources, adding the new channels back gives the original samples.
//   2. The centre channel and the LFE channel of a 5.1 or 7.1 source are never
//      touched, so dialogue stays where the mixer put it.
//   3. No bass goes up. Up-firing Atmos speakers cannot play it.
//   4. Sudden sounds stay where they are. Only diffuse sound is lifted.
//
// How: every pair of channels is split, band by band, into a located part (what
// both channels share, or what one has alone) and a diffuse part (rain, room,
// crowd: about as loud on both sides, but not the same). Only the diffuse part
// moves, so a voice or a violin in the same band stays where it was.
#pragma once
#include <memory>
#include <vector>

#include "fft.h"

namespace oh {

// Input slots. A source fills the ones it has.
enum In { L, R, C, LFE, LS, RS, LB, RB, NIN };

// Output order is the usual one for 7.1.4: L R C LFE Ls Rs Lrs Rrs Lfh Rfh Lrh Rrh.
enum Out { oL, oR, oC, oLFE, oLS, oRS, oLB, oRB, oTFL, oTFR, oTRL, oTRR, NOUT };

// Which groups of channels really carry sound. Values between 0 and 1 are used
// while live mode fades from one kind of source to another.
struct Presence {
    float centre = 1;    // discrete centre channel
    float surround = 1;  // side surrounds
    float back = 1;      // back surrounds
    float mono = 0;      // everything is in the centre: spread only the reverb tail
    float top = 0;       // the source brings its own ceiling sound: lift nothing
};

struct EngineConfig {
    int fft = 2048;  // 2048 for files, 1024 for live use
    double sampleRate = 48000;
    float strength = 1.0f;  // scales how much diffuse sound is lifted
};

class Engine {
public:
    explicit Engine(const EngineConfig& cfg);
    ~Engine();

    int hop() const { return hop_; }
    int latency() const { return n_ - hop_; }  // output lags input by this many samples

    void setPresence(const Presence& p) { presence_ = p; }

    // Takes hop() samples per input slot (a null pointer means silence) and
    // writes hop() samples per output channel.
    void process(const float* const in[NIN], float* const out[NOUT]);

private:
    struct Pair;   // two related input channels and what was measured about them
    struct Synth;  // two output signals being rebuilt from spectra

    // Every movement of sound between speakers has its own entry, so process()
    // can subtract exactly what it added elsewhere.
    enum Move {
        FrontGone,                    // everything taken out of L and R
        CentreNew,                    // slot 0: added to C. slot 1: taken out of C (mono)
        SideNew, BackNew,             // surrounds made from L/R (or from a mono centre)
        TopFrontNew, TopRearNew,      // heights made from L/R (or from a mono centre)
        SideToTopFront, SideToTopRear, SideToBack,
        BackToTopRear,
        MOVES
    };

    void push(Pair& p, const float* a, const float* b);
    void measure(Pair& p);
    void frontStage();
    void monoStage(float amount);
    void surroundStage();
    void toBins(const std::vector<float>& bands, std::vector<float>& bins) const;
    void toBins(std::vector<float>& bins) const { toBins(band_, bins); }
    float lifting() const { return strength_ * (1 - presence_.top); }

    int n_, hop_, bins_, bands_;
    float strength_, norm_;
    Presence presence_;
    Fft fft_;
    std::vector<float> window_, re_, im_;

    std::vector<int> bandOf_, lerpFrom_;
    std::vector<float> lerpFrac_;
    std::vector<float> heightWeight_, surroundWeight_, centreWeight_, smooth_;
    float maskUp_, maskDown_, monoSmooth_;

    std::unique_ptr<Pair> front_, side_, back_, mid_;
    std::unique_ptr<Synth> syn_[MOVES];
    std::vector<float> lfe_, band_, crossR_, crossI_, bin_[6];

    double midPower_ = 0, sidePower_ = 0;
    float monoLike_ = 0;
    std::vector<std::vector<float>> tailPast_;
    std::vector<float> tailNow_, tailMask_, tailPower_, tailRe_, tailIm_;
    size_t tailPos_ = 0;
};

// Safety limiter shared by all channels, so the sound picture never shifts. It
// changes nothing at all unless a sample would pass full scale.
class Limiter {
public:
    explicit Limiter(int channels, double sampleRate = 48000, int lookahead = 96, float ceiling = 0.99999f);
    int latency() const { return look_; }
    // Some equipment plays channel "above" in channel "below", this much quieter. That sum must stay under full scale too.
    void holdSum(int below, int above, float gain) { sums_.push_back({below, above, gain}); }
    void process(float* const* ch, int n);  // in place, delayed by latency()
    float lowestGain() const { return lowest_; }
    long long limitedSamples() const { return limited_; }

private:
    struct Sum {
        int below, above;
        float gain;
    };
    int channels_, look_;
    std::vector<Sum> sums_;
    float ceiling_, release_, held_ = 1, lowest_ = 1;
    double sum_;
    long long t_ = 0, limited_ = 0;
    std::vector<std::vector<float>> delay_;
    std::vector<float> heldPast_;
    std::vector<std::pair<long long, float>> minima_;  // rising queue: smallest gain in the window first
    size_t head_ = 0;
};

}  // namespace oh
