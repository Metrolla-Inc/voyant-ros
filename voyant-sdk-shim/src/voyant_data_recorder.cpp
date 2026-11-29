// Metrolla implementation of voyant-api's VoyantRecorder (voyant_api/voyant_data_recorder.hpp,
// SDK 1.0.1), written from the shipped headers and their documentation only, on the
// voyant_recorder_* entry points of voyant_recorder_ffi.hpp. See voyant-sdk-shim/README.md.

#include <voyant_data_recorder.hpp>

#include <iostream>
#include <vector>

namespace {

std::string currentPath(const VoyantRecorderC* handle)
{
    // The FFI returns the path's full length; a value >= capacity means it was truncated.
    std::vector<char> buf(512, '\0');
    for (;;)
    {
        const uintptr_t n = voyant_recorder_current_file_path(handle, buf.data(), buf.size());
        if (n < buf.size())
        {
            return std::string(buf.data(), n);
        }
        buf.assign(n + 1, '\0');
    }
}

} // namespace

VoyantRecorder::VoyantRecorder(const VoyantRecorderConfig& config)
    : recorderHandle_(nullptr)
    , finalized_(false)
    , lastErrorMsg_()
    , finalFrames_()
    , finalSplits_()
    , finalPath_()
{
    std::vector<char> err(1024, '\0');
    recorderHandle_ = new VoyantRecorderC(voyant_recorder_create(
        config.outputPath.c_str(), config.timestampFilename, config.overwrite, config.framesPerFile,
        config.durationPerFile, config.sizePerFileMb, config.maxTotalFrames, config.maxTotalDuration,
        config.maxTotalSizeMb, err.data(), err.size()));
    if (recorderHandle_->_recorder == nullptr)
    {
        lastErrorMsg_ = err.data();
    }
}

VoyantRecorder::~VoyantRecorder()
{
    if (!finalized_ && isValid())
    {
        finalize();
    }
    delete recorderHandle_;
    recorderHandle_ = nullptr;
}

RecordResult VoyantRecorder::recordFrame(const VoyantFrame& frame)
{
    if (finalized_ || !isValid())
    {
        return RecordResult::Error;
    }
    const VoyantFrameMeta meta = frame.toMeta();
    const PointDataV1*    pts  = frame.points_.empty() ? nullptr : frame.points_.data();
    switch (voyant_recorder_record_frame(recorderHandle_, &meta, pts))
    {
    case 0:
        return RecordResult::Ok;
    case 1:
        return RecordResult::Split;
    case 2:
        return RecordResult::Finished;
    case -1:
    case -2:
        return RecordResult::Error;
    default:
        return RecordResult::Unknown;
    }
}

bool VoyantRecorder::finalize()
{
    if (finalized_)
    {
        return true;  // already finalized: a second call succeeds and does nothing (observed)
    }
    if (!isValid())
    {
        return false;
    }
    // finalize consumes the recorder, so keep what stays readable afterwards first.
    const int32_t frames = voyant_recorder_frames_recorded(recorderHandle_);
    const int32_t splits = voyant_recorder_split_count(recorderHandle_);
    if (frames >= 0)
    {
        finalFrames_ = static_cast<size_t>(frames);
    }
    if (splits >= 0)
    {
        finalSplits_ = static_cast<size_t>(splits);
    }
    finalPath_ = currentPath(recorderHandle_);

    const int32_t rc         = voyant_recorder_finalize(*recorderHandle_);
    recorderHandle_->_recorder = nullptr;
    finalized_               = true;
    if (rc == 1)
    {
        // The summary Voyant's wrapper prints on stdout (observed, black box).
        const size_t files = finalSplits_.value_or(0);
        std::cout << "Recording finalized: " << finalFrames_.value_or(0) << " total frames in " << files
                  << (files == 1 ? " file" : " files") << std::endl;
    }
    return rc == 1;
}

std::optional<size_t> VoyantRecorder::getTotalFramesRecorded() const
{
    if (finalized_)
    {
        return finalFrames_;
    }
    if (!isValid())
    {
        return std::nullopt;
    }
    const int32_t n = voyant_recorder_frames_recorded(recorderHandle_);
    return n < 0 ? std::nullopt : std::optional<size_t>(static_cast<size_t>(n));
}

std::optional<size_t> VoyantRecorder::getSplitCount() const
{
    if (finalized_)
    {
        return finalSplits_;
    }
    if (!isValid())
    {
        return std::nullopt;
    }
    const int32_t n = voyant_recorder_split_count(recorderHandle_);
    return n < 0 ? std::nullopt : std::optional<size_t>(static_cast<size_t>(n));
}

bool VoyantRecorder::isValid() const
{
    return recorderHandle_ != nullptr && recorderHandle_->_recorder != nullptr;
}

std::string VoyantRecorder::getLastError() const
{
    return lastErrorMsg_;
}

std::string VoyantRecorder::getCurrentFilePath() const
{
    if (finalized_)
    {
        return finalPath_;
    }
    if (!isValid())
    {
        return {};
    }
    return currentPath(recorderHandle_);
}
