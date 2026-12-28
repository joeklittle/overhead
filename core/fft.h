// Complex FFT for power-of-two sizes. Split real/imaginary arrays, Stockham
// auto-sort, radix 2. Small on purpose: two real channels share one transform,
// so a whole film costs a few minutes of a single processor thread.
#pragma once
#include <cmath>
#include <cstring>
#include <utility>
#include <vector>

namespace oh {

class Fft {
public:
    explicit Fft(int n) : n_(n), br_(n), bi_(n) {
        for (int l = n / 2; l >= 1; l /= 2)
            for (int j = 0; j < l; ++j) {
                const double a = -3.14159265358979323846 * j / l;
                wr_.push_back(static_cast<float>(std::cos(a)));
                wi_.push_back(static_cast<float>(std::sin(a)));
            }
    }

    int size() const { return n_; }

    void forward(float* re, float* im) { run(re, im); }

    // Unscaled inverse: the result is n times too large. Swapping the real and
    // imaginary parts turns the forward transform into the inverse one.
    void inverse(float* re, float* im) { run(im, re); }

private:
    void run(float* re, float* im) {
        float *xr = re, *xi = im, *yr = br_.data(), *yi = bi_.data();
        const float *wr = wr_.data(), *wi = wi_.data();
        int m = 1;
        for (int l = n_ / 2; l >= 1; l /= 2, m *= 2) {
            for (int j = 0; j < l; ++j)
                butterflies(xr + j * m, xi + j * m, xr + (j + l) * m, xi + (j + l) * m,
                            yr + 2 * j * m, yi + 2 * j * m, yr + (2 * j + 1) * m, yi + (2 * j + 1) * m,
                            wr[j], wi[j], m);
            wr += l;
            wi += l;
            std::swap(xr, yr);
            std::swap(xi, yi);
        }
        if (xr != re) {
            std::memcpy(re, xr, sizeof(float) * n_);
            std::memcpy(im, xi, sizeof(float) * n_);
        }
    }

    static void butterflies(const float* __restrict ar, const float* __restrict ai,
                            const float* __restrict br, const float* __restrict bi,
                            float* __restrict pr, float* __restrict pi,
                            float* __restrict qr, float* __restrict qi,
                            float cr, float ci, int m) {
        for (int k = 0; k < m; ++k) {
            const float dr = ar[k] - br[k], di = ai[k] - bi[k];
            pr[k] = ar[k] + br[k];
            pi[k] = ai[k] + bi[k];
            qr[k] = dr * cr - di * ci;
            qi[k] = dr * ci + di * cr;
        }
    }

    int n_;
    std::vector<float> wr_, wi_, br_, bi_;
};

}  // namespace oh
