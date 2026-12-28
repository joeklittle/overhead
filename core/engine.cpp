#include "engine.h"

#include <algorithm>

namespace oh {
namespace {

// ---- tuning -----------------------------------------------------------------
// Diffuse sound is dealt out band by band, like cards: every band goes mostly to
// one speaker, the next band to the next speaker in the pattern. Two speakers
// playing the same thing would waste level and blur into one image between them.
enum Seat { Stay, TopF, TopR, Side, Back };
struct Deal { int len, seats; Seat order[6]; };
constexpr Deal kFrontFull{2, 2, {Stay, TopF}};                          // L/R when surrounds exist
constexpr Deal kFrontStereo{6, 5, {Stay, TopF, Side, Stay, TopR, Back}};  // L/R feeding the whole room
constexpr Deal kSide51{4, 3, {Stay, TopR, Back, TopR}};
constexpr Deal kSide71{4, 3, {Stay, TopF, Stay, TopR}};
constexpr Deal kBack71{2, 2, {Stay, TopR}};
constexpr float kMainShare = 0.92f;     // of a band, to the speaker whose turn it is
constexpr float kBandEdge = 0.5f;       // width of the crossfade between two bands; 1 = the whole way
constexpr float kStereoMatrix = 0.90f;  // out-of-phase sound (Dolby Surround encoded stereo)
constexpr float kPhantomRear = 0.80f;   // 5.1: sound common to both surrounds, to the back pair
constexpr float kTailCap = 0.50f;       // mono: most that may leave the centre
constexpr float kOnset = 2.5f;       // power jump that counts as a sudden sound
constexpr float kGateLowDb = -82.f;  // per band: below this nothing moves (tape hiss)
constexpr float kGateHighDb = -70.f;
constexpr float kSqrtHalf = 0.70710678f;
constexpr float kTiny = 1e-20f;

float smoothstep(float lo, float hi, float x) {
    const float t = std::clamp((x - lo) / (hi - lo), 0.0f, 1.0f);
    return t * t * (3 - 2 * t);
}
float logStep(float loHz, float hiHz, float hz) {
    return smoothstep(std::log2(loHz), std::log2(hiHz), std::log2(std::max(hz, 1.0f)));
}
float erb(float hz) { return 21.4f * std::log10(1 + 0.00437f * hz); }
float decibels(float power) { return 10 * std::log10(power + kTiny); }

// Left and right are one step apart in the pattern, which keeps them different.
float dealt(const Deal& d, Seat seat, int band, int channel) {
    return d.order[(band + channel) % d.len] == seat ? kMainShare : (1 - kMainShare) / (d.seats - 1);
}

}  // namespace

// ---- working storage --------------------------------------------------------

struct Engine::Pair {
    Pair(int n, int bins, int bands)
        : crossR(bands), crossI(bands), mixR(bands), mixI(bands), inPhase(bands), antiPhase(bands) {
        for (int c = 0; c < 2; ++c) {
            hist[c].assign(n, 0);
            for (auto* v : {&xr[c], &xi[c], &dr[c], &di[c]}) v->assign(bins, 0);
            for (auto* v : {&pow[c], &avg[c], &own[c], &lift[c]}) v->assign(bands, 0);
        }
    }
    std::vector<float> hist[2];                 // last n samples
    std::vector<float> xr[2], xi[2];            // spectrum of the current frame
    std::vector<float> dr[2], di[2];            // its located part. The rest is diffuse
    std::vector<float> pow[2];                  // band power, this frame
    std::vector<float> avg[2], crossR, crossI;  // band power and cross power, smoothed
    std::vector<float> own[2], mixR, mixI;      // the located part, built from this channel and the other one
    std::vector<float> lift[2];                 // how much of the diffuse part may move
    std::vector<float> inPhase, antiPhase;      // how far the located part is in the middle, or out of phase
};

struct Engine::Synth {
    Synth(int n, int bins, int hop) : hop_(hop) {
        for (int c = 0; c < 2; ++c) {
            acc_[c].assign(n, 0);
            yr[c].assign(bins, 0);
            yi[c].assign(bins, 0);
            out[c].assign(hop, 0);
        }
    }
    void add(int c, int k, float re, float im) {
        yr[c][k] += re;
        yi[c][k] += im;
    }

    // Turns the collected spectra into the next hop of two signals.
    void render(Fft& fft, const std::vector<float>& win, std::vector<float>& re, std::vector<float>& im) {
        const int n = fft.size(), half = n / 2;
        if (used) {
            for (int c = 0; c < 2; ++c) yi[c][0] = yi[c][half] = 0;  // no imaginary part at 0 and Nyquist
            re[0] = yr[0][0];
            im[0] = yr[1][0];
            re[half] = yr[0][half];
            im[half] = yr[1][half];
            for (int k = 1; k < half; ++k) {
                re[k] = yr[0][k] - yi[1][k];
                im[k] = yi[0][k] + yr[1][k];
                re[n - k] = yr[0][k] + yi[1][k];
                im[n - k] = yr[1][k] - yi[0][k];
            }
            fft.inverse(re.data(), im.data());
            const float scale = 1.0f / (2.0f * n);  // four overlapping windows add up to 2
            for (int i = 0; i < n; ++i) {
                acc_[0][i] += re[i] * win[i] * scale;
                acc_[1][i] += im[i] * win[i] * scale;
            }
            for (int c = 0; c < 2; ++c) {
                std::fill(yr[c].begin(), yr[c].end(), 0.0f);
                std::fill(yi[c].begin(), yi[c].end(), 0.0f);
            }
            ringing_ = n / hop_;
            used = false;
        }
        for (int c = 0; c < 2; ++c) {
            if (ringing_ > 0) {
                std::copy_n(acc_[c].begin(), hop_, out[c].begin());
                std::copy(acc_[c].begin() + hop_, acc_[c].end(), acc_[c].begin());
                std::fill(acc_[c].end() - hop_, acc_[c].end(), 0.0f);
            } else {
                std::fill(out[c].begin(), out[c].end(), 0.0f);
            }
        }
        if (ringing_ > 0) --ringing_;
    }

    std::vector<float> yr[2], yi[2], out[2];
    bool used = false;

private:
    std::vector<float> acc_[2];
    int hop_, ringing_ = 0;
};

// ---- setup ------------------------------------------------------------------

Engine::Engine(const EngineConfig& cfg)
    : n_(cfg.fft), hop_(cfg.fft / 4), bins_(cfg.fft / 2 + 1), strength_(cfg.strength), fft_(cfg.fft) {
    window_.resize(n_);
    re_.resize(n_);
    im_.resize(n_);
    for (int i = 0; i < n_; ++i)
        window_[i] = static_cast<float>(std::sqrt(0.5 - 0.5 * std::cos(2 * 3.14159265358979323846 * i / n_)));
    norm_ = 4.0f / (static_cast<float>(n_) * n_);  // band power to mean square

    const float hz = static_cast<float>(cfg.sampleRate / n_);
    bands_ = static_cast<int>(erb(static_cast<float>(cfg.sampleRate / 2))) + 1;
    bandOf_.resize(bins_);
    lerpFrom_.resize(bins_);
    lerpFrac_.resize(bins_);
    for (int k = 0; k < bins_; ++k) {
        const float e = erb(k * hz);
        bandOf_[k] = std::min(static_cast<int>(e), bands_ - 1);
        const float at = std::max(e - 0.5f, 0.0f);  // band b is centred on b + 0.5
        lerpFrom_[k] = std::min(static_cast<int>(at), bands_ - 2);
        lerpFrac_[k] = std::clamp((at - lerpFrom_[k] - 0.5f) / kBandEdge + 0.5f, 0.0f, 1.0f);
    }

    const float hopMs = static_cast<float>(1000.0 * hop_ / cfg.sampleRate);
    for (int b = 0; b < bands_; ++b) {
        const float f = (std::pow(10.0f, (b + 0.5f) / 21.4f) - 1) / 0.00437f;
        heightWeight_.push_back(logStep(150, 700, f));
        surroundWeight_.push_back(logStep(100, 300, f));
        centreWeight_.push_back(logStep(60, 120, f));
        smooth_.push_back(std::exp(-hopMs / (250.0f - 150.0f * logStep(200, 2000, f))));
    }
    maskUp_ = 1 - std::exp(-hopMs / 60.0f);
    maskDown_ = 1 - std::exp(-hopMs / 12.0f);
    monoSmooth_ = 1 - std::exp(-hopMs / 5000.0f);

    for (auto* p : {&front_, &side_, &back_, &mid_}) *p = std::make_unique<Pair>(n_, bins_, bands_);
    for (auto& s : syn_) s = std::make_unique<Synth>(n_, bins_, hop_);
    lfe_.assign(n_, 0);
    for (auto* v : {&band_, &crossR_, &crossI_, &tailNow_, &tailMask_, &tailPower_}) v->assign(bands_, 0);
    for (auto& v : bin_) v.assign(bins_, 0);
    tailPast_.assign(std::max(1L, std::lround(64.0f / hopMs)), std::vector<float>(bands_, 0));
}

Engine::~Engine() = default;

// ---- analysis ---------------------------------------------------------------

void Engine::push(Pair& p, const float* a, const float* b) {
    const float* in[2] = {a, b};
    for (int c = 0; c < 2; ++c) {
        auto& h = p.hist[c];
        std::copy(h.begin() + hop_, h.end(), h.begin());
        if (in[c]) std::copy_n(in[c], hop_, h.end() - hop_);
        else std::fill(h.end() - hop_, h.end(), 0.0f);
    }
}

void Engine::measure(Pair& p) {
    for (int i = 0; i < n_; ++i) {
        re_[i] = p.hist[0][i] * window_[i];
        im_[i] = p.hist[1][i] * window_[i];
    }
    fft_.forward(re_.data(), im_.data());
    // two real channels were packed into one transform: take them apart again
    for (int k = 0; k < bins_; ++k) {
        const int m = (n_ - k) & (n_ - 1);
        p.xr[0][k] = 0.5f * (re_[k] + re_[m]);
        p.xi[0][k] = 0.5f * (im_[k] - im_[m]);
        p.xr[1][k] = 0.5f * (im_[k] + im_[m]);
        p.xi[1][k] = 0.5f * (re_[m] - re_[k]);
    }

    for (auto* v : {&p.pow[0], &p.pow[1], &crossR_, &crossI_}) std::fill(v->begin(), v->end(), 0.0f);
    for (int k = 1; k < bins_ - 1; ++k) {
        const int b = bandOf_[k];
        const float ar = p.xr[0][k], ai = p.xi[0][k], br = p.xr[1][k], bi = p.xi[1][k];
        p.pow[0][b] += ar * ar + ai * ai;
        p.pow[1][b] += br * br + bi * bi;
        crossR_[b] += ar * br + ai * bi;
        crossI_[b] += ai * br - ar * bi;
    }

    for (int b = 0; b < bands_; ++b) {
        const float a = smooth_[b];
        for (int c = 0; c < 2; ++c) p.avg[c][b] = a * p.avg[c][b] + (1 - a) * p.pow[c][b];
        p.crossR[b] = a * p.crossR[b] + (1 - a) * crossR_[b];
        p.crossI[b] = a * p.crossI[b] + (1 - a) * crossI_[b];

        // The band is taken as one located sound plus diffuse sound. How much is
        // diffuse follows from how alike the channels are, counted from the weaker
        // one, so a loud sound on one side alone is located. The least-squares
        // (Wiener) estimate of the located part of each channel is then
        //     x - diffuse * inverse(covariance) * x
        const float s1 = p.avg[0][b] + kTiny, s2 = p.avg[1][b] + kTiny, low = std::min(s1, s2), high = std::max(s1, s2);
        const float cross = std::hypot(p.crossR[b], p.crossI[b]);
        const float alike = std::min(1.0f, cross / (std::sqrt(s1) * std::sqrt(s2))), diffuse = (1 - alike) * low;
        p.own[0][b] = 1 - low / (s1 * (1 + alike));
        p.own[1][b] = 1 - low / (s2 * (1 + alike));
        p.mixR[b] = p.crossR[b] / (high * (1 + alike));
        p.mixI[b] = p.crossI[b] / (high * (1 + alike));

        const float a1 = std::sqrt(std::max(0.0f, s1 - diffuse)), a2 = std::sqrt(std::max(0.0f, s2 - diffuse));
        const float centred = 2 * std::min(a1, a2) / (a1 + a2 + kTiny);
        const float phase = p.crossR[b] / (cross + kTiny);
        p.inPhase[b] += (centred * smoothstep(0.2f, 0.9f, phase) - p.inPhase[b]) * maskUp_;
        p.antiPhase[b] += (centred * smoothstep(0.3f, 0.9f, -phase) - p.antiPhase[b]) * maskUp_;

        // The estimate finds less diffuse power than there is: beside a located sound
        // in both channels only half of it, and in the louder channel only as much as
        // its lead over the quieter one allows. Make up for both, the second up to a
        // lead of 3 dB, because the louder channel's estimate also holds a trace of
        // the located sound. More than all may move: what is lifted too much is
        // missing below, so the sum is still the original.
        const float gate = smoothstep(kGateLowDb, kGateHighDb, decibels(norm_ * std::max(s1, s2)));
        for (int c = 0; c < 2; ++c) {
            // A jump far above the running level is a sudden, located sound. It
            // must not leak upwards, so this acts at once, without smoothing.
            const float steady = std::min(1.0f, (kOnset * p.avg[c][b] + kTiny) / (p.pow[c][b] + kTiny));
            const float whole = std::sqrt((1 + alike) * std::min(2.0f, (c ? s2 : s1) / low));
            p.lift[c][b] = whole * steady * steady * gate;
        }
    }

    auto &own1 = bin_[0], &own2 = bin_[1], &mixR = bin_[2], &mixI = bin_[3];
    toBins(p.own[0], own1);
    toBins(p.own[1], own2);
    toBins(p.mixR, mixR);
    toBins(p.mixI, mixI);
    for (int k = 0; k < bins_; ++k) {
        const float ar = p.xr[0][k], ai = p.xi[0][k], br = p.xr[1][k], bi = p.xi[1][k];
        p.dr[0][k] = own1[k] * ar + mixR[k] * br - mixI[k] * bi;
        p.di[0][k] = own1[k] * ai + mixR[k] * bi + mixI[k] * br;
        p.dr[1][k] = own2[k] * br + mixR[k] * ar + mixI[k] * ai;
        p.di[1][k] = own2[k] * bi + mixR[k] * ai - mixI[k] * ar;
    }
}

void Engine::toBins(const std::vector<float>& bands, std::vector<float>& bins) const {
    for (int k = 0; k < bins_; ++k) {
        const int b = lerpFrom_[k];
        bins[k] = bands[b] + (bands[b + 1] - bands[b]) * lerpFrac_[k];
    }
}

// ---- stages -----------------------------------------------------------------

// L and R. With a full 5.1 or 7.1 source this only lifts diffuse sound to the
// front heights. Without a centre or surrounds it also builds those.
void Engine::frontStage() {
    Pair& f = *front_;
    measure(f);
    const float has = presence_.surround, open = 1 - has, noCentre = 1 - presence_.centre, strength = lifting();
    const bool derive = open > 0 || noCentre > 0;
    auto &topF = bin_[0], &topR = bin_[1], &spread = bin_[2], &matrix = bin_[3], &centre = bin_[4], &toBack = bin_[5];
    Synth &gone = *syn_[FrontGone], &tf = *syn_[TopFrontNew];
    gone.used = tf.used = true;

    if (derive) {
        for (auto m : {CentreNew, SideNew, BackNew, TopRearNew}) syn_[m]->used = true;
        for (int b = 0; b < bands_; ++b) band_[b] = noCentre * centreWeight_[b] * f.inPhase[b];
        toBins(centre);
        for (int b = 0; b < bands_; ++b) band_[b] = open * kStereoMatrix * surroundWeight_[b] * f.antiPhase[b];
        toBins(matrix);

        double both = 0, cross = 0;
        for (int b = 0; b < bands_; ++b) {
            both += double(f.avg[0][b]) + f.avg[1][b];
            cross += 2.0 * f.crossR[b];
        }
        midPower_ += (both + cross - midPower_) * monoSmooth_;
        sidePower_ += (std::max(0.0, both - cross) - sidePower_) * monoSmooth_;
        const float ratio = decibels(static_cast<float>((sidePower_ + 1e-12) / (midPower_ + 1e-12)));
        monoLike_ = noCentre * (1 - smoothstep(-45, -30, ratio));
    } else {
        monoLike_ = 0;
    }

    for (int c = 0; c < 2; ++c) {
        const auto &xr = f.xr[c], &xi = f.xi[c], &dr = f.dr[c], &di = f.di[c];
        if (!derive) {
            for (int b = 0; b < bands_; ++b)
                band_[b] = strength * heightWeight_[b] * dealt(kFrontFull, TopF, b, c) * f.lift[c][b];
            toBins(topF);
            for (int k = 0; k < bins_; ++k) {
                const float re = topF[k] * (xr[k] - dr[k]), im = topF[k] * (xi[k] - di[k]);
                tf.add(c, k, re, im);
                gone.add(c, k, re, im);
            }
            continue;
        }
        for (int b = 0; b < bands_; ++b)
            band_[b] = strength * heightWeight_[b] * f.lift[c][b] *
                       (has * dealt(kFrontFull, TopF, b, c) + open * dealt(kFrontStereo, TopF, b, c));
        toBins(topF);
        for (int b = 0; b < bands_; ++b)
            band_[b] = open * strength * heightWeight_[b] * f.lift[c][b] * dealt(kFrontStereo, TopR, b, c);
        toBins(topR);
        for (int b = 0; b < bands_; ++b)
            band_[b] = open * surroundWeight_[b] * f.lift[c][b] * (dealt(kFrontStereo, Side, b, c) + dealt(kFrontStereo, Back, b, c));
        toBins(spread);
        for (int b = 0; b < bands_; ++b) {
            const float side = dealt(kFrontStereo, Side, b, c), back = dealt(kFrontStereo, Back, b, c);
            band_[b] = back / (side + back);
        }
        toBins(toBack);

        const auto &er = f.dr[1 - c], &ei = f.di[1 - c];
        const float turn = c ? -1.0f : 1.0f;  // +90 degrees left, -90 right: puts a matrix surround in phase
        for (int k = 0; k < bins_; ++k) {
            const float cr = 0.5f * centre[k] * (dr[k] + er[k]), ci = 0.5f * centre[k] * (di[k] + ei[k]);
            const float rr = dr[k] - cr, ri = di[k] - ci;          // located, once the centre is out
            const float ar = xr[k] - dr[k], ai = xi[k] - di[k];  // diffuse
            const float t1 = topF[k], t2 = topR[k], sp = spread[k], mx = matrix[k];
            tf.add(c, k, t1 * ar, t1 * ai);
            syn_[TopRearNew]->add(c, k, t2 * ar, t2 * ai);
            const float sr = sp * ar - turn * mx * ri, si = sp * ai + turn * mx * rr;
            syn_[SideNew]->add(c, k, (1 - toBack[k]) * sr, (1 - toBack[k]) * si);
            syn_[BackNew]->add(c, k, toBack[k] * sr, toBack[k] * si);
            const float all = t1 + t2 + sp;
            gone.add(c, k, cr + all * ar + mx * rr, ci + all * ai + mx * ri);
            syn_[CentreNew]->add(0, k, kSqrtHalf * cr, kSqrtHalf * ci);  // both sides together: 1.414 x
        }
    }
}

// Mono has no left and right to compare. Direct sound stays in the centre; the
// decaying tail of the recording's own room is spread over eight speakers, each
// taking its own bands, so the sum is still the original.
void Engine::monoStage(float amount) {
    const bool discrete = presence_.mono > 0;  // a real mono track, not stereo with two equal sides
    Synth& centre = *syn_[CentreNew];
    if (discrete) {
        measure(*mid_);
        tailRe_ = mid_->xr[0];
        tailIm_ = mid_->xi[0];
    } else {
        tailRe_ = centre.yr[0];
        tailIm_ = centre.yi[0];
    }
    std::fill(tailPower_.begin(), tailPower_.end(), 0.0f);
    for (int k = 1; k < bins_ - 1; ++k)
        tailPower_[bandOf_[k]] += tailRe_[k] * tailRe_[k] + tailIm_[k] * tailIm_[k];

    auto& past = tailPast_[tailPos_];  // smoothed band power 64 ms ago
    const float cap = std::min(0.8f, lifting() * kTailCap) * amount;
    for (int b = 0; b < bands_; ++b) {
        // A room with 0.6 s reverberation time falls 6.4 dB in 64 ms. Sound
        // that falls no faster is tail. Anything new is direct sound.
        const float now = tailPower_[b];
        const float gate = smoothstep(kGateLowDb, kGateHighDb, decibels(norm_ * now));
        const float want = std::min(1.0f, 0.229f * past[b] / (now + kTiny)) * cap * gate;
        tailMask_[b] += (want - tailMask_[b]) * (want < tailMask_[b] ? maskDown_ : maskUp_);
        tailNow_[b] = 0.7f * tailNow_[b] + 0.3f * now;
        past[b] = tailNow_[b];
    }
    tailPos_ = (tailPos_ + 1) % tailPast_.size();

    struct Target { Move move; int ch; const std::vector<float>& weight; };
    const Target targets[8] = {{SideNew, 0, surroundWeight_}, {TopFrontNew, 1, heightWeight_},
                               {BackNew, 1, surroundWeight_}, {TopRearNew, 0, heightWeight_},
                               {SideNew, 1, surroundWeight_}, {TopFrontNew, 0, heightWeight_},
                               {BackNew, 0, surroundWeight_}, {TopRearNew, 1, heightWeight_}};
    for (int t = 0; t < 8; ++t) {
        for (int b = 0; b < bands_; ++b) band_[b] = b % 8 == t ? tailMask_[b] * targets[t].weight[b] : 0.0f;
        toBins(bin_[0]);
        Synth& to = *syn_[targets[t].move];
        to.used = true;
        for (int k = 0; k < bins_; ++k) {
            const float re = bin_[0][k] * tailRe_[k], im = bin_[0][k] * tailIm_[k];
            to.add(targets[t].ch, k, re, im);
            if (discrete) centre.add(1, k, re, im);
            else centre.add(0, k, -re, -im);
        }
    }
    centre.used = true;
}

// Side and back surrounds: diffuse sound goes to the heights. For 5.1 the back
// pair is made here too, from what both surrounds have in common.
void Engine::surroundStage() {
    const float hasBack = presence_.back, split = 1 - hasBack, strength = lifting();
    Pair& s = *side_;
    measure(s);
    for (auto m : {SideToTopFront, SideToTopRear, SideToBack}) syn_[m]->used = true;
    for (int c = 0; c < 2; ++c) {
        auto &upFront = bin_[0], &upRear = bin_[1], &toBack = bin_[2], &middle = bin_[3];
        auto up = [&](float share, int b) { return strength * heightWeight_[b] * share * s.lift[c][b]; };
        // 7.1 side surrounds stand between the front and the rear heights
        for (int b = 0; b < bands_; ++b) band_[b] = hasBack * up(dealt(kSide71, TopF, b, c), b);
        toBins(upFront);
        for (int b = 0; b < bands_; ++b)
            band_[b] = up(hasBack * dealt(kSide71, TopR, b, c) + split * dealt(kSide51, TopR, b, c), b);
        toBins(upRear);
        for (int b = 0; b < bands_; ++b)
            band_[b] = split * surroundWeight_[b] * s.lift[c][b] * dealt(kSide51, Back, b, c);
        toBins(toBack);
        for (int b = 0; b < bands_; ++b) band_[b] = split * surroundWeight_[b] * kPhantomRear * s.inPhase[b];
        toBins(middle);
        for (int k = 0; k < bins_; ++k) {
            const float dr = s.dr[c][k], di = s.di[c][k], ar = s.xr[c][k] - dr, ai = s.xi[c][k] - di;
            const float f = upFront[k], r = upRear[k], b = toBack[k], m = middle[k];
            syn_[SideToTopFront]->add(c, k, f * ar, f * ai);
            syn_[SideToTopRear]->add(c, k, r * ar, r * ai);
            syn_[SideToBack]->add(c, k, b * ar + m * dr, b * ai + m * di);
        }
    }

    if (hasBack <= 0) return;
    Pair& r = *back_;
    measure(r);
    syn_[BackToTopRear]->used = true;
    for (int c = 0; c < 2; ++c) {
        for (int b = 0; b < bands_; ++b)
            band_[b] = hasBack * strength * heightWeight_[b] * dealt(kBack71, TopR, b, c) * r.lift[c][b];
        toBins(bin_[0]);
        for (int k = 0; k < bins_; ++k)
            syn_[BackToTopRear]->add(c, k, bin_[0][k] * (r.xr[c][k] - r.dr[c][k]), bin_[0][k] * (r.xi[c][k] - r.di[c][k]));
    }
}

// ---- one hop ----------------------------------------------------------------

void Engine::process(const float* const in[NIN], float* const out[NOUT]) {
    push(*front_, in[L], in[R]);
    push(*mid_, in[C], nullptr);
    push(*side_, in[LS], in[RS]);
    push(*back_, in[LB], in[RB]);
    std::copy(lfe_.begin() + hop_, lfe_.end(), lfe_.begin());
    if (in[LFE]) std::copy_n(in[LFE], hop_, lfe_.end() - hop_);
    else std::fill(lfe_.end() - hop_, lfe_.end(), 0.0f);

    frontStage();
    const float mono = std::max(presence_.mono, monoLike_);
    if (mono > 0) monoStage(mono);
    if (presence_.surround > 0) surroundStage();
    for (auto& s : syn_) s->render(fft_, window_, re_, im_);

    // The oldest hop of each history is the moment now being played. Take away
    // what moved, add it where it went.
    auto moved = [&](Move m, int c) { return syn_[m]->out[c].data(); };
    for (int c = 0; c < 2; ++c) {
        const float *gone = moved(FrontGone, c), *sideNew = moved(SideNew, c), *backNew = moved(BackNew, c);
        const float *topF = moved(TopFrontNew, c), *topR = moved(TopRearNew, c);
        const float *sF = moved(SideToTopFront, c), *sR = moved(SideToTopRear, c), *sB = moved(SideToBack, c);
        const float* bR = moved(BackToTopRear, c);
        const float *f = front_->hist[c].data(), *s = side_->hist[c].data(), *b = back_->hist[c].data();
        for (int i = 0; i < hop_; ++i) {
            out[oL + c][i] = f[i] - gone[i];
            out[oLS + c][i] = s[i] - sF[i] - sR[i] - sB[i] + sideNew[i];
            out[oLB + c][i] = b[i] - bR[i] + sB[i] + backNew[i];
            out[oTFL + c][i] = topF[i] + sF[i];
            out[oTRL + c][i] = topR[i] + sR[i] + bR[i];
        }
    }
    const float *added = moved(CentreNew, 0), *taken = moved(CentreNew, 1), *m = mid_->hist[0].data();
    for (int i = 0; i < hop_; ++i) {
        out[oC][i] = m[i] + added[i] - taken[i];
        out[oLFE][i] = lfe_[i];
    }
}

// ---- limiter ----------------------------------------------------------------

Limiter::Limiter(int channels, double sampleRate, int lookahead, float ceiling)
    : channels_(channels), look_(lookahead), ceiling_(ceiling),
      release_(static_cast<float>(1 - std::exp(-1 / (0.080 * sampleRate)))), sum_(lookahead),
      delay_(channels, std::vector<float>(lookahead, 0)), heldPast_(lookahead, 1.0f) {}

void Limiter::process(float* const* ch, int n) {
    for (int i = 0; i < n; ++i, ++t_) {
        const size_t slot = static_cast<size_t>(t_ % look_);
        float peak = 0;
        for (int c = 0; c < channels_; ++c) peak = std::max(peak, std::fabs(ch[c][i]));
        for (const Sum& s : sums_) peak = std::max(peak, std::fabs(ch[s.below][i] + s.gain * ch[s.above][i]));
        const float need = peak > ceiling_ ? ceiling_ / peak : 1.0f;

        // smallest gain needed by any sample inside the look-ahead window
        while (head_ < minima_.size() && minima_[head_].first < t_ - look_) ++head_;
        while (minima_.size() > head_ && minima_.back().second >= need) minima_.pop_back();
        if (need < 1) minima_.emplace_back(t_, need);
        if (head_ > 4096 || head_ == minima_.size()) {
            minima_.erase(minima_.begin(), minima_.begin() + head_);
            head_ = 0;
        }
        const float smallest = head_ < minima_.size() ? minima_[head_].second : 1.0f;

        held_ = std::min(smallest, held_ + (1 - held_) * release_);
        if (held_ > 0.9998f && smallest >= 1) held_ = 1;  // any closer, and rounding would stop it short of 1 for good
        sum_ += held_ - heldPast_[slot];
        heldPast_[slot] = held_;
        float gain = static_cast<float>(sum_ / look_);
        if (gain > 0.999999f) gain = 1;  // exact pass-through when idle
        if (gain < 1) {
            ++limited_;
            lowest_ = std::min(lowest_, gain);
        }
        for (int c = 0; c < channels_; ++c) {
            const float late = delay_[c][slot];
            delay_[c][slot] = ch[c][i];
            ch[c][i] = late * gain;
        }
    }
}

}  // namespace oh
