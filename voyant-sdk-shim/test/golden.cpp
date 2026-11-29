// Golden check for voyant-sdk-shim: the same program is linked once against Voyant's four C++
// wrapper libraries and once against ours, and both runs must print byte-identical output.
//
//   golden RECORDING.vynt OUT_DIR
//
// For the recording: every frame read at rate 0 (as fast as possible) without and with invalid
// points, its counters, timestamps, identity and FNV-1a 64 hashes of the frame metadata and the
// point array; then every frame recorded again with VoyantRecorder and that copy read back the
// same way. Also the pure parts: makeLinescanCommand, CarbonConfig, toSdlCommand, a CarbonClient
// that is created and destroyed without starting, and the error paths of playback and recorder.
// No sensor and no network: the client is never started.

#include <carbon_client.hpp>
#include <carbon_config.hpp>
#include <voyant_data_recorder.hpp>
#include <voyant_playback.hpp>

#include <cstdio>
#include <cstring>
#include <iostream>
#include <string>

namespace {

uint64_t fnv(const void* data, size_t n, uint64_t h = 1469598103934665603ull)
{
    const auto* p = static_cast<const unsigned char*>(data);
    for (size_t i = 0; i < n; ++i)
    {
        h ^= p[i];
        h *= 1099511628211ull;
    }
    return h;
}

struct Summary
{
    size_t   frames = 0;
    uint64_t all    = 1469598103934665603ull;
};

// Hash of everything a frame exposes through the public API (the meta region is private, so it
// is reached through what the public accessors return).
uint64_t frameHash(const VoyantFrame& f)
{
    uint64_t h = fnv(f.points().data(), f.points().size() * sizeof(PointData));
    const uint32_t idx = f.frameIndex();
    const int64_t  s   = f.timestampSeconds();
    const int32_t  ns  = f.timestampNanoseconds();
    h                  = fnv(&idx, sizeof idx, h);
    h                  = fnv(&s, sizeof s, h);
    h                  = fnv(&ns, sizeof ns, h);
    const std::string dev = f.deviceId();
    h                     = fnv(dev.data(), dev.size(), h);
    const bool cs         = f.carriesState();
    h                     = fnv(&cs, sizeof cs, h);
    if (cs)
    {
        const SensorState st = *f.sensorState();
        const HostState   hs = *f.hostState();
        h                    = fnv(&st, sizeof st, h);
        h                    = fnv(&hs, sizeof hs, h);
    }
    const auto xyz = f.xyz();
    return fnv(xyz.data(), xyz.size() * sizeof(VoyantVec3), h);
}

Summary play(const std::string& path, bool keepInvalid, VoyantRecorder* rec, const char* label)
{
    Summary        sum;
    VoyantPlayback pb(0.0, false, keepInvalid);
    std::cout << label << " valid=" << pb.isValid() << " apiVersion-before-open='" << pb.apiVersion() << "'\n";
    if (!pb.openFile(path))
    {
        std::cout << label << " open failed: " << pb.getLastError() << "\n";
        return sum;
    }
    std::cout << label << " apiVersion='" << pb.apiVersion() << "'\n";
    while (pb.nextFrame())
    {
        const VoyantFrame& f = pb.currentFrame();
        const uint64_t     h = frameHash(f);
        sum.all              = fnv(&h, sizeof h, sum.all);
        if (sum.frames < 3 || sum.frames % 50 == 0)
        {
            std::cout << label << " #" << pb.currentFrameIndex() << " ts=" << pb.currentFrameTimestamp()
                      << " frame_index=" << f.frameIndex() << " n=" << f.nPoints() << " valid=" << f.nValidPoints()
                      << " state=" << f.carriesState() << " dev=" << f.deviceId() << " hash=" << std::hex << h
                      << std::dec << "\n";
        }
        if (rec != nullptr)
        {
            const RecordResult r = rec->recordFrame(f);
            if (r != RecordResult::Ok && r != RecordResult::Split)
            {
                std::cout << label << " record result " << static_cast<int>(r) << " at frame " << sum.frames << "\n";
            }
        }
        ++sum.frames;
    }
    std::cout << label << " frames=" << sum.frames << " processed=" << pb.getFramesProcessed()
              << " loops=" << pb.getLoopsCompleted() << " last_error='" << pb.getLastError() << "' all=" << std::hex
              << sum.all << std::dec << "\n";
    return sum;
}

} // namespace

int main(int argc, char** argv)
{
    if (argc != 3)
    {
        std::cerr << "usage: golden RECORDING.vynt OUT_DIR\n";
        return 2;
    }
    const std::string recording = argv[1];
    const std::string outDir    = argv[2];

    // Pure functions.
    const SdlCommandParams line = makeLinescanCommand(SdlState::PointCloud, 2.5f, 0.0f);
    std::cout << "linescan req=" << int(line.req_state) << " hfov=" << line.hfov_deg << " center=" << line.hfov_center_deg
              << " fps=" << line.frame_rate_fps << " bw=" << line.ramp_bandwidth_ghz << " ramp_len=" << int(line.ramp_length)
              << "\n";
    try
    {
        SensorState zero{};
        const SdlCommandParams c = toSdlCommand(zero);
        std::cout << "toSdlCommand(zero) ok req=" << int(c.req_state) << "\n";
    }
    catch (const std::runtime_error&)
    {
        std::cout << "toSdlCommand(zero) threw runtime_error\n";
    }
    {
        CarbonConfig cfg;
        cfg.setBindAddr("127.0.0.1:0").setGroupAddr("239.255.48.84").setInterfaceAddr("0.0.0.0").setRangeMax(50.0f);
        std::cout << "fromJson(missing) null=" << (CarbonConfig::fromJson(outDir + "/no-such.json") == nullptr) << "\n";
        CarbonClient client(cfg);
        std::cout << "client running-before-start=" << client.isRunning() << " capturing=" << client.isDiagnosticCapturing()
                  << " capture_error='" << client.diagnosticCaptureError() << "' sync_quality="
                  << int(static_cast<uint8_t>(client.getTimeSyncState().quality)) << "\n";
        CarbonClient::resetTerminationFlag();
        std::cout << "terminated=" << CarbonClient::isTerminated() << "\n";
    }

    // Error paths.
    {
        VoyantPlayback pb;
        std::cout << "open(missing)=" << pb.openFile(outDir + "/no-such.vynt") << " error_empty=" << pb.getLastError().empty()
                  << " next_after_failed_open=" << pb.nextFrame() << "\n";
        VoyantRecorderConfig bad(outDir + "/not-vynt.txt");
        VoyantRecorder       r(bad);
        std::cout << "recorder(not .vynt) valid=" << r.isValid() << " error_empty=" << r.getLastError().empty()
                  << " frames=" << r.getTotalFramesRecorded().has_value() << " path='" << r.getCurrentFilePath() << "'\n";
    }

    // The recording, without and with invalid points, and recorded again.
    play(recording, true, nullptr, "keep-invalid");
    VoyantRecorderConfig cfg(outDir + "/copy.vynt");
    cfg.timestampFilename = false;
    cfg.overwrite         = true;
    Summary first;
    {
        VoyantRecorder rec(cfg);
        std::cout << "recorder valid=" << rec.isValid() << " path=" << rec.getCurrentFilePath().substr(outDir.size()) << "\n";
        first = play(recording, false, &rec, "original");
        std::cout << "recorder frames=" << rec.getTotalFramesRecorded().value_or(999999) << " splits="
                  << rec.getSplitCount().value_or(999999) << " finalize=" << rec.finalize() << " after: valid=" << rec.isValid()
                  << " frames=" << rec.getTotalFramesRecorded().value_or(999999) << " splits="
                  << rec.getSplitCount().value_or(999999) << " path=" << rec.getCurrentFilePath().substr(outDir.size())
                  << " finalize-again=" << rec.finalize() << "\n";
    }
    const Summary copy = play(outDir + "/copy.vynt", false, nullptr, "copy");
    std::cout << "copy equals original: " << (copy.frames == first.frames && copy.all == first.all) << "\n";
    return 0;
}
