// Recording writer for the smoke test (docker/smoke/smoke.sh) and for the test fixture
// (tests/fixtures/recordings): writes a synthetic .vynt recording with voyant-api's own recorder
// (VoyantRecorder, as Voyant's synthetic_scene_example does) and one reference line per frame, so
// check_recording.py can match the clouds the driver publishes from the file with the frames
// written, point for point.
//
// Usage: vynt_writer OUT.vynt REFERENCE FRAMES FPS POINTS [START_SECONDS]
//
// Each frame holds POINTS points on a grid whose range moves from frame to frame; every seventh
// point is a dropped return (drop_reason 2), which playback must leave out (the driver publishes
// valid points only). The frames are synthetic (VoyantFrame::synthetic, device id SIM-SW): no
// sensor made them. Frame i starts at START_SECONDS (default 1700000000) + i / FPS.
//
// Reference line per frame, the format of frame_dump.cpp: 0 (no receive time), frame seconds,
// frame nanoseconds, frame index, number of points, number of valid points, FNV-1a 64 of all
// points and of the valid points (37 bytes per point, as the driver publishes them), device id.
#include <logging_utils_ffi.hpp>
#include <voyant_data_recorder.hpp>
#include <voyant_frame.hpp>

#include <cinttypes>
#include <cmath>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <limits>
#include <optional>
#include <string>
#include <vector>

namespace
{
struct Fnv
{
  uint64_t h = 1469598103934665603ULL;
  void add(const void *data, size_t n)
  {
    const auto *p = static_cast<const unsigned char *>(data);
    for(size_t i = 0; i < n; ++i)
    {
      h ^= p[i];
      h *= 1099511628211ULL;
    }
  }
};

// The 37 bytes frame_dump.cpp hashes per point (the cloud's fields without their padding).
void pack(unsigned char *rec, const PointData &p, const VoyantVec3 &xyz, uint32_t frame_index)
{
  float pos[3] = {xyz.x, xyz.y, xyz.z};
  if(!(p.range_m > 0.0f))
  {
    pos[0] = pos[1] = pos[2] = std::numeric_limits<float>::quiet_NaN();
  }
  const float vs[2] = {p.doppler_mps, p.snr};
  std::memcpy(rec, pos, 12);
  std::memcpy(rec + 12, vs, 8);
  rec[20] = p.drop_reason;
  std::memcpy(rec + 21, &p.timestamp_nanosecs, 4);
  std::memcpy(rec + 25, &p.azimuth_idx, 2);
  std::memcpy(rec + 27, &p.elevation_idx, 2);
  std::memcpy(rec + 29, &p.calibrated_reflectance, 4);
  std::memcpy(rec + 33, &frame_index, 4);
}

std::vector<PointData> scene(uint32_t frame, size_t n_points, double period_s)
{
  const size_t columns = 64;
  const float pi = 3.14159265f;
  std::vector<PointData> points;
  points.reserve(n_points);
  for(size_t i = 0; i < n_points; ++i)
  {
    const size_t az = i % columns;
    const size_t el = i / columns;
    PointData point{};
    point.range_m = 8.0f + 0.25f * static_cast<float>(frame % 40) + 0.01f * static_cast<float>(i % 97);
    point.azimuth_rad = (static_cast<float>(az) / (columns - 1) - 0.5f) * (pi / 2.0f);
    point.elevation_rad = (0.5f - static_cast<float>(el) / 32.0f) * (pi / 9.0f);
    point.doppler_mps = 0.1f * static_cast<float>(static_cast<int>(i % 21) - 10);
    point.snr = 15.0f + static_cast<float>(i % 13);
    point.calibrated_reflectance = -20.0f + static_cast<float>(i % 17);
    point.timestamp_nanosecs =
        static_cast<uint32_t>(period_s * 1e9 * static_cast<double>(i) / static_cast<double>(n_points));
    point.azimuth_idx = static_cast<uint16_t>(az);
    point.elevation_idx = static_cast<uint16_t>(el);
    point.drop_reason = i % 7 == 3 ? 2 : DROP_REASON_VALID;
    points.push_back(point);
  }
  return points;
}
} // namespace

int main(int argc, char **argv)
{
  if(argc != 6 && argc != 7)
  {
    std::fprintf(stderr, "usage: vynt_writer OUT.vynt REFERENCE FRAMES FPS POINTS [START_SECONDS]\n");
    return 2;
  }
  voyant_log_init_c();
  const uint32_t frames = static_cast<uint32_t>(std::atoi(argv[3]));
  const double fps = std::atof(argv[4]);
  const size_t n_points = static_cast<size_t>(std::atoi(argv[5]));
  const int64_t start_seconds = argc == 7 ? std::atoll(argv[6]) : 1700000000;
  if(fps <= 0.0 || n_points == 0)
  {
    std::fprintf(stderr, "vynt_writer: FPS and POINTS must be positive\n");
    return 2;
  }
  const double period_s = 1.0 / fps;
  const int64_t period_ns = static_cast<int64_t>(1e9 / fps);

  VoyantRecorderConfig config(argv[1]);
  config.timestampFilename = false;
  config.overwrite = true;
  VoyantRecorder recorder(config);
  if(!recorder.isValid())
  {
    std::fprintf(stderr, "vynt_writer: %s: %s\n", argv[1], recorder.getLastError().c_str());
    return 1;
  }
  std::FILE *reference = std::fopen(argv[2], "w");
  if(reference == nullptr)
  {
    std::perror(argv[2]);
    return 1;
  }

  // The scan the scene claims (Voyant's synthetic_scene_example declares one the same way).
  SdlCommandParams sdl{};
  sdl.req_state = static_cast<uint8_t>(SdlState::PointCloud);
  sdl.frame_rate_fps = static_cast<float>(fps);
  sdl.hfov_deg = 90.0f;
  sdl.hfov_center_deg = 0.0f;
  sdl.ramp_bandwidth_ghz = 8.0f;

  for(uint32_t i = 0; i < frames; ++i)
  {
    const int64_t total_ns = static_cast<int64_t>(i) * period_ns;
    VoyantFrame::SyntheticFrameDesc desc;
    desc.source = ProductId::SoftwareSimulator;
    desc.timestampSeconds = start_seconds + total_ns / 1000000000;
    desc.timestampNanoseconds = static_cast<int32_t>(total_ns % 1000000000);
    desc.frameIndex = 1000 + i;
    std::optional<VoyantFrame> made = VoyantFrame::synthetic(scene(i, n_points, period_s), desc);
    std::optional<VoyantFrame> frame = made ? made->withSdl(sdl) : std::nullopt;
    if(!frame)
    {
      std::fprintf(stderr, "vynt_writer: could not build frame %u\n", i);
      return 1;
    }
    if(recorder.recordFrame(*frame) != RecordResult::Ok)
    {
      std::fprintf(stderr, "vynt_writer: could not record frame %u\n", i);
      return 1;
    }
    const std::vector<PointData> &points = frame->points();
    const std::vector<VoyantVec3> xyz = frame->xyz();
    Fnv all, ok;
    size_t n_ok = 0;
    for(size_t k = 0; k < points.size(); ++k)
    {
      unsigned char rec[37];
      pack(rec, points[k], xyz[k], frame->frameIndex());
      all.add(rec, sizeof(rec));
      if(isValidPoint(points[k]))
      {
        ok.add(rec, sizeof(rec));
        ++n_ok;
      }
    }
    std::fprintf(reference,
                 "0 %" PRId64 " %d %u %zu %zu %016" PRIx64 " %016" PRIx64 " %s\n",
                 static_cast<int64_t>(frame->timestampSeconds()),
                 static_cast<int>(frame->timestampNanoseconds()),
                 static_cast<unsigned>(frame->frameIndex()),
                 points.size(),
                 n_ok,
                 all.h,
                 ok.h,
                 frame->deviceId().c_str());
  }
  std::fclose(reference);
  if(!recorder.finalize())
  {
    std::fprintf(stderr, "vynt_writer: could not finalize %s\n", argv[1]);
    return 1;
  }
  std::fprintf(stderr, "vynt_writer: %u frames of %zu points at %g Hz in %s\n", frames, n_points, fps, argv[1]);
  return 0;
}
