// Which spatial sound format is switched on for a device. Kept apart from
// live.cpp because the Windows Runtime headers take long to compile.
#include <windows.h>
#include <winrt/Windows.Foundation.h>
#include <winrt/Windows.Media.Audio.h>

#include <string>
#include <vector>

namespace oh {

using winrt::Windows::Media::Audio::SpatialAudioDeviceConfiguration;
using S = winrt::Windows::Media::Audio::SpatialAudioFormatSubtype;

// The name of a format, by the id that Windows gives for the one that is switched on.
std::string spatialFormatName(const std::wstring& id) {
    auto number = [](const wchar_t* text) {
        GUID g{};
        CLSIDFromString(text, &g);
        return g;
    };
    const GUID on = number(id.c_str());
    if (on == GUID{}) return "off";  // Windows says so with an id of zeros
    auto is = [&](const winrt::hstring& format) { return on == number(format.c_str()); };
    if (is(S::WindowsSonic())) return "Windows Sonic for Headphones";
    if (is(S::DTSHeadphoneX())) return "DTS Headphone:X";
    if (is(S::DTSXUltra())) return "DTS:X Ultra";
    if (is(S::DolbyAtmosForHomeTheater())) return "Dolby Atmos for home theater";
    if (is(S::DolbyAtmosForHeadphones())) return "Dolby Atmos for Headphones";
    if (is(S::DolbyAtmosForSpeakers())) return "Dolby Atmos for speakers";
    try {
        if (is(S::DTSXForHomeTheater())) return "DTS:X for home theater";
    } catch (...) {  // this Windows is older than that format
    }
    return "other spatial format";
}

std::string spatialFormat(const std::wstring& endpointId) {
    try {
        const std::wstring path = L"\\\\?\\SWD#MMDEVAPI#" + endpointId + L"#{e6327cad-dcec-4949-ae8a-991e976a79d2}";
        const auto cfg = SpatialAudioDeviceConfiguration::GetForDeviceId(path);
        return cfg.IsSpatialAudioSupported() ? spatialFormatName(cfg.ActiveSpatialAudioFormat().c_str()) : "unsupported";
    } catch (...) {
        return "unknown";
    }
}

// Whether Windows offers DTS:X for home theater for a device. It keeps a list of the formats that the equipment and its
// driver can take, with the id of each, whether or not their programs are installed: without DTS in what a TV reports,
// this one is not in it. The list is not documented, so if there is none, nothing is claimed.
std::string offersDtsX(const std::vector<std::string>& formats, const std::wstring& endpointId) {
    try {
        const std::wstring path = L"\\\\?\\SWD#MMDEVAPI#" + endpointId + L"#{e6327cad-dcec-4949-ae8a-991e976a79d2}";
        if (!endpointId.empty() && SpatialAudioDeviceConfiguration::GetForDeviceId(path).IsSpatialAudioFormatSupported(S::DTSXForHomeTheater())) return "yes";
    } catch (...) {
    }
    if (formats.empty()) return "unknown";
    GUID id{};
    CLSIDFromString(L"{10201B4A-3322-4967-BF40-2CAA9BAFCA44}", &id);  // DTSXForHomeTheater, which an older Windows cannot name
    const std::string wanted(reinterpret_cast<const char*>(&id), sizeof id);
    for (const auto& f : formats)
        if (f.find(wanted) != std::string::npos) return "yes";
    return "no";
}

// Every format that this Windows can name, and its id. For the tests.
std::string spatialFormatNames() {
    std::string all;
    auto add = [&](const std::wstring& id) { all += (all.empty() ? "\"" : ",\"") + spatialFormatName(id) + "\""; };
    add(L"");
    add(L"{00000000-0000-0000-0000-000000000000}");
    add(L"{12345678-0000-0000-0000-000000000000}");
    for (const auto& id : {S::WindowsSonic(), S::DTSHeadphoneX(), S::DTSXUltra(), S::DolbyAtmosForHomeTheater(), S::DolbyAtmosForHeadphones(), S::DolbyAtmosForSpeakers()}) add(id.c_str());
    try {
        add(S::DTSXForHomeTheater().c_str());
    } catch (...) {
    }
    return all;
}

}  // namespace oh
