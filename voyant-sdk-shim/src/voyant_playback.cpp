// Metrolla implementation of voyant-api's VoyantPlayback (voyant_api/voyant_playback.hpp,
// SDK 1.0.1), written from the shipped headers and their documentation only, on the
// voyant_playback_* entry points of voyant_playback_base_ffi.hpp. See voyant-sdk-shim/README.md.

#include <voyant_playback.hpp>

#include <cstdio>
#include <thread>
#include <vector>

namespace {

VoyantPlaybackBaseC* base(void* handle)
{
    return static_cast<VoyantPlaybackBaseC*>(handle);
}

// A rate below this plays as fast as possible (voyant_playback.hpp).
constexpr double kMinPacedRate = 0.001;

} // namespace

VoyantPlayback::VoyantPlayback(double rate, bool loop, bool keep_invalid_points)
    : playbackHandle(new VoyantPlaybackBaseC(voyant_playback_create(keep_invalid_points)))
    , playbackRate(rate)
    , looping(loop)
    , prevTimestamp(0)
    , startTime()
    , firstFrameTimestamp(0)
    , firstFrame(true)
    , framesProcessed(0)
    , loopsCompleted(0)
    , lastErrorMsg()
    , currentFrameData()
{
    if (base(playbackHandle)->_playback == nullptr)
    {
        lastErrorMsg = "voyant_playback_create() failed";
    }
}

VoyantPlayback::~VoyantPlayback()
{
    if (playbackHandle != nullptr)
    {
        voyant_playback_free(*base(playbackHandle));
        delete base(playbackHandle);
        playbackHandle = nullptr;
    }
}

bool VoyantPlayback::openFile(const std::string& filePath)
{
    if (!isValid())
    {
        setError("invalid playback instance");
        return false;
    }
    std::vector<char> err(1024, '\0');
    if (voyant_playback_open_file(base(playbackHandle), filePath.c_str(), err.data(), err.size()) != 1)
    {
        // A failed open leaves any already-open file usable, so the current frame stays as it is.
        lastErrorMsg = err.data();
        return false;
    }
    lastErrorMsg.clear();
    // The start message Voyant's wrapper prints on stdout (observed, black box).
    if (playbackRate < kMinPacedRate)
    {
        std::printf("Starting playback as fast as possible%s...\n", looping ? " (with loopback)" : "");
    }
    else
    {
        std::printf("Starting playback at %fx speed%s...\n", playbackRate, looping ? " (with loopback)" : "");
    }
    std::printf("(Press Ctrl+C to stop)\n");
    std::fflush(stdout);
    framesProcessed = 0;
    loopsCompleted  = 0;
    resetTiming();
    return true;
}

bool VoyantPlayback::nextFrame()
{
    if (!isValid())
    {
        setError("invalid playback instance");
        return false;
    }
    int32_t rc = voyant_playback_next_frame(base(playbackHandle));
    if (rc == 0 && looping)
    {
        // End of file: rewind at most once per call, so an empty recording ends playback.
        if (voyant_playback_reset(base(playbackHandle)) != 1)
        {
            setError("could not rewind the recording");
            return false;
        }
        ++loopsCompleted;
        resetTiming();
        rc = voyant_playback_next_frame(base(playbackHandle));
    }
    if (rc == 0)
    {
        return false;  // end of file (not an error)
    }
    if (rc < 0)
    {
        setError(rc == -2 ? "invalid playback instance" : "error reading the next frame");
        return false;
    }
    if (!parseCurrentFrame())
    {
        setError("could not read the frame's points");
        return false;
    }
    ++framesProcessed;
    applyTiming(currentFrameTimestamp());
    return true;
}

const VoyantFrame& VoyantPlayback::currentFrame() const
{
    return currentFrameData;
}

VoyantFrame& VoyantPlayback::currentFrame()
{
    return currentFrameData;
}

uint64_t VoyantPlayback::currentFrameTimestamp()
{
    uint64_t ts = 0;
    if (!isValid() || voyant_playback_current_frame_timestamp(base(playbackHandle), &ts) != 1)
    {
        return 0;
    }
    return ts;
}

size_t VoyantPlayback::currentFrameIndex()
{
    uintptr_t index = 0;
    if (!isValid() || voyant_playback_current_frame_index(base(playbackHandle), &index) != 1)
    {
        return 0;
    }
    return static_cast<size_t>(index);
}

std::string VoyantPlayback::apiVersion()
{
    if (!isValid())
    {
        return {};
    }
    std::vector<char> buf(64, '\0');
    while (buf.size() <= 4096)
    {
        if (voyant_playback_api_version(base(playbackHandle), buf.data(), buf.size()) == 1)
        {
            return std::string(buf.data());
        }
        buf.assign(buf.size() * 2, '\0');  // too small, or no file open: try once more larger
    }
    return {};
}

size_t VoyantPlayback::getFramesProcessed() const
{
    return framesProcessed;
}

size_t VoyantPlayback::getLoopsCompleted() const
{
    return loopsCompleted;
}

bool VoyantPlayback::isValid() const
{
    return playbackHandle != nullptr && base(playbackHandle)->_playback != nullptr;
}

std::string VoyantPlayback::getLastError() const
{
    return lastErrorMsg;
}

void VoyantPlayback::applyTiming(uint64_t currentTimestamp)
{
    if (playbackRate < kMinPacedRate)
    {
        prevTimestamp = currentTimestamp;
        return;  // as fast as possible
    }
    if (firstFrame)
    {
        firstFrame          = false;
        firstFrameTimestamp = currentTimestamp;
        startTime           = std::chrono::steady_clock::now();
        prevTimestamp       = currentTimestamp;
        return;
    }
    if (currentTimestamp > firstFrameTimestamp)
    {
        const double elapsedNs = static_cast<double>(currentTimestamp - firstFrameTimestamp) / playbackRate;
        std::this_thread::sleep_until(startTime + std::chrono::nanoseconds(static_cast<int64_t>(elapsedNs)));
    }
    prevTimestamp = currentTimestamp;
}

void VoyantPlayback::resetTiming()
{
    firstFrame          = true;
    firstFrameTimestamp = 0;
    prevTimestamp       = 0;
}

bool VoyantPlayback::parseCurrentFrame()
{
    currentFrameData.meta_ = voyant_playback_frame_meta(base(playbackHandle));
    currentFrameData.points_.resize(currentFrameData.meta_.n_points);
    const int64_t copied = voyant_playback_frame_points(base(playbackHandle), currentFrameData.points_.data(),
                                                        currentFrameData.points_.size());
    if (copied < 0)
    {
        return false;
    }
    currentFrameData.points_.resize(static_cast<size_t>(copied));
    currentFrameData.meta_.n_points = currentFrameData.points_.size();
    return true;
}

void VoyantPlayback::setError(const std::string& message)
{
    lastErrorMsg     = message;
    currentFrameData = VoyantFrame();
}
