// Writes a master the way studios keep one for Dolby Atmos, as a set of three files. The encoder for DTS:X, which is not Dolby's, reads it:
//
//   NAME.atmos           what is in it: a 7.1 bed and four objects under the ceiling
//   NAME.atmos.metadata  where every track plays
//   NAME.atmos.audio     the sound, 12 tracks of 24 bits, as an Apple CAF file, which has no 4 GB limit
//
// The word autoTrim is left out: the encoder for DTS:X does not know it and stops there.
#pragma once
#include <algorithm>
#include <bit>
#include <cmath>
#include <cstdint>
#include <cstdio>
#include <filesystem>
#include <stdexcept>
#include <string>
#include <vector>

namespace oh {

class MasterWriter {
public:
    // path: NAME.atmos, where NAME begins with a letter or a digit, or the names inside the files would need quotes
    MasterWriter(const std::wstring& path, int sampleRate) : path_(path), rate_(sampleRate) {
        file_ = create(L".audio");
        setvbuf(file_, nullptr, _IOFBF, 4 << 20);
        header();
    }
    ~MasterWriter() {
        if (file_) std::fclose(file_);
    }
    MasterWriter(const MasterWriter&) = delete;
    MasterWriter& operator=(const MasterWriter&) = delete;

    void write(const float* const* ch, int frames) {
        std::string bytes(static_cast<size_t>(frames) * kTracks * 3, '\0');
        char* p = bytes.data();
        for (int i = 0; i < frames; ++i)
            for (int c = 0; c < kTracks; ++c) {
                const long v = std::clamp(std::lround(ch[c][i] * 8388608.0f), -8388608L, 8388607L);
                *p++ = static_cast<char>(v);
                *p++ = static_cast<char>(v >> 8);
                *p++ = static_cast<char>(v >> 16);
            }
        put(bytes);
        frames_ += frames;
    }

    // The file that names the other two comes last. Without it there is no master, so the encoder never finds half of one.
    void close() {
        if (_fseeki64(file_, 0, SEEK_SET)) throw std::runtime_error("cannot finish the output file");
        header();
        finish();
        file_ = create(L".metadata");
        put(places());
        finish();
        file_ = create(L"");
        put(contents());
        finish();
    }

private:
    struct Object {
        const char* name;
        int x, y;  // -1 is left and back, 1 is right and front. All of them are at the ceiling.
    };
    static constexpr const char* kBed[] = {"L", "R", "C", "LFE", "Lss", "Rss", "Lrs", "Rrs"};
    // In the corners, each one plays from a single ceiling speaker, or on systems without any from the speaker below it.
    static constexpr Object kCeiling[] = {{"Ceiling front left", -1, 1}, {"Ceiling front right", 1, 1}, {"Ceiling back left", -1, -1}, {"Ceiling back right", 1, -1}};
    static constexpr int kFirstObject = 10;  // numbers 0 to 9 belong to the bed
    static constexpr int kTracks = 12;

    FILE* create(const wchar_t* ending) const {
        const std::wstring path = path_ + ending;
        // the prefix lifts Windows' limit of 260 letters
        const bool drive = path.size() > 2 && path[1] == L':' && path[2] == L'\\';
        FILE* f = _wfsopen((drive ? L"\\\\?\\" + path : path).c_str(), L"wb", _SH_DENYWR);  // others may read it meanwhile
        if (!f) throw std::runtime_error("cannot create the output file");
        return f;
    }
    void put(const std::string& s) {
        if (std::fwrite(s.data(), 1, s.size(), file_) != s.size()) throw std::runtime_error("the disk is full or not writable");
    }
    void finish() {
        // Going back to the head has written the last of the sound, but fseek does not say how that went. ferror does.
        const bool bad = std::fflush(file_) != 0 || std::ferror(file_);
        std::fclose(file_);
        file_ = nullptr;
        if (bad) throw std::runtime_error("the disk is full or not writable");
    }

    // ---- the head of the sound: numbers begin with their highest byte, but samples with their lowest ----

    template <class T> static std::string number(T v) {
        std::string s;
        for (int shift = 8 * (sizeof v - 1); shift >= 0; shift -= 8) s += static_cast<char>(v >> shift);
        return s;
    }
    void header() {
        const uint32_t frame = kTracks * 3;
        put("caff" + number<uint16_t>(1) + number<uint16_t>(0) +
            "desc" + number<uint64_t>(32) + number(std::bit_cast<uint64_t>(double(rate_))) + "lpcm" + number<uint32_t>(2) +
            number<uint32_t>(frame) + number<uint32_t>(1) + number<uint32_t>(kTracks) + number<uint32_t>(24) +
            "data" + number<uint64_t>(4 + frames_ * frame) + number<uint32_t>(0));
    }

    // ---- the two texts ----

    std::string contents() const {
        const std::u8string u = std::filesystem::path(path_).filename().u8string();
        const std::string name(u.begin(), u.end());
        std::string s =
            "version: 0.5.1\n"
            "presentations:\n"
            "  - type: home\n"
            "    simplified: false\n"
            "    metadata: " + name + ".metadata\n"
            "    audio: " + name + ".audio\n"
            "    offset: 0.0\n"
            "    fps: 24\n"
            "    scBedConfiguration: [3]\n"
            "    creationTool: Overhead\n"
            "    creationToolVersion: 1.3.0\n"
            // "warping" lets a 5.1 system play the sides from its surrounds alone. Without it, half of them comes from the front.
            "    warpMode: warping\n"
            "    trimMode:\n";
        // Systems of 5.1 and 7.1 without ceiling speakers: the ceiling 3 dB down and the rest as it is gives back the film's own sound.
        for (const char* system : {"SomeSurroundsNoHeights", "ManySurroundsNoHeights"})
            s += "      " + std::string(system) + ":\n        surroundTrim: 0\n        heightTrim: -3\n";
        s += "    bedInstances:\n      - channels:\n";
        int id = 0;
        for (const char* channel : kBed) s += "          - channel: " + std::string(channel) + "\n            ID: " + std::to_string(id++) + "\n";
        s += "    objects:\n";
        id = kFirstObject;
        for (const Object& o : kCeiling) s += "      - description: " + std::string(o.name) + "\n        ID: " + std::to_string(id++) + "\n";
        return s;
    }

    // Nothing moves, so every track is described once, for its first sample.
    std::string places() const {
        const auto event = [](int id, const std::string& place, const std::string& kind, const char* headphones) {
            return "  - ID: " + std::to_string(id) + "\n    samplePos: 0\n    active: true\n" + place +
                   "    importance: 1\n    gain: 0\n    rampLength: 0\n    trimBypass: false\n" + kind +
                   "    headTrackMode: undefined\n    binauralRenderMode: " + headphones + "\n";
        };
        std::string s = "sampleRate: " + std::to_string(rate_) + "\nevents:\n";
        for (int id = 0; id < static_cast<int>(std::size(kBed)); ++id) s += event(id, "", "", "off");
        int id = kFirstObject;
        for (const Object& o : kCeiling)
            s += event(id++, "    pos: [" + std::to_string(o.x) + ", " + std::to_string(o.y) + ", 1]\n    snap: false\n    elevation: true\n    zones: all\n    size: 0\n    decorr: 0\n",
                       "    dialog: -1\n    music: -1\n    screenFactor: 0\n    depthFactor: 0.25\n", "undefined");
        return s;
    }

    std::wstring path_;
    FILE* file_ = nullptr;
    int rate_;
    uint64_t frames_ = 0;
};

}  // namespace oh
