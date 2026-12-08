// Lists the frames of a .vynt recording as voyant-api reads them (VoyantPlayback, dropped returns
// left out, as the driver plays it), one reference line per frame in the format of
// vynt_writer.cpp and frame_dump.cpp, so check_recording.py can match the clouds the driver
// publishes from a recording that was not written here (TESTING.md, the bench run with a real
// recording).
//
// Usage: vynt_dump FILE.vynt REFERENCE [MAX_FRAMES]
#include <logging_utils_ffi.hpp>
#include <voyant_playback.hpp>

#include <cinttypes>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <limits>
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
} // namespace

int main(int argc, char **argv)
{
  if(argc != 3 && argc != 4)
  {
    std::fprintf(stderr, "usage: vynt_dump FILE.vynt REFERENCE [MAX_FRAMES]\n");
    return 2;
  }
  voyant_log_init_c();
  const long max_frames = argc == 4 ? std::atol(argv[3]) : 0;
  VoyantPlayback player(0.0, false, false);
  if(!player.isValid() || !player.openFile(argv[1]))
  {
    std::fprintf(stderr, "vynt_dump: %s: %s\n", argv[1], player.getLastError().c_str());
    return 1;
  }
  std::FILE *reference = std::fopen(argv[2], "w");
  if(reference == nullptr)
  {
    std::perror(argv[2]);
    return 1;
  }
  long frames = 0;
  while((max_frames == 0 || frames < max_frames) && player.nextFrame())
  {
    const VoyantFrame &frame = player.currentFrame();
    const std::vector<PointData> &points = frame.points();
    const std::vector<VoyantVec3> xyz = frame.xyz();
    Fnv all, ok;
    size_t n_ok = 0;
    for(size_t k = 0; k < points.size(); ++k)
    {
      unsigned char rec[37];
      pack(rec, points[k], xyz[k], frame.frameIndex());
      all.add(rec, sizeof(rec));
      if(isValidPoint(points[k]))
      {
        ok.add(rec, sizeof(rec));
        ++n_ok;
      }
    }
    std::fprintf(reference,
                 "0 %" PRId64 " %d %u %zu %zu %016" PRIx64 " %016" PRIx64 " %s\n",
                 static_cast<int64_t>(frame.timestampSeconds()),
                 static_cast<int>(frame.timestampNanoseconds()),
                 static_cast<unsigned>(frame.frameIndex()),
                 points.size(),
                 n_ok,
                 all.h,
                 ok.h,
                 frame.deviceId().c_str());
    ++frames;
  }
  std::fclose(reference);
  if(!player.getLastError().empty())
  {
    std::fprintf(stderr, "vynt_dump: after %ld frames: %s\n", frames, player.getLastError().c_str());
    return 1;
  }
  std::fprintf(stderr, "vynt_dump: %ld frames (recording written by voyant-api %s)\n", frames,
               player.apiVersion().c_str());
  return 0;
}
