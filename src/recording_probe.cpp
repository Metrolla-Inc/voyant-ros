// Metrolla: voyant_recording_probe, the start-up check of a recording by the library that will
// play it (docs/METROLLA_DRIVER_CONTRACT.md, "Recording playback"). Not vendor code.
//
//   voyant_recording_probe FILE [MAX_FRAMES]
//
// Opens FILE with voyant-api's VoyantPlayback (as the node does) and reads up to MAX_FRAMES
// frames (default 20) as fast as the file gives. The last line of stdout is one JSON object
// (the library prints its own start lines before it):
//   {"ok": true, "api_version": "...", "frames_read": N, "end_of_file": bool, "points": N,
//    "device_id": "...", "carries_state": bool, "first_stamp_ns": N, "last_stamp_ns": N,
//    "period_ns": N}
// or {"ok": false, "error": "..."} with exit 1: a file the library does not open (not a
// recording, or one made before voyant-api 1.0: its message names voyant_recording_migrate), a
// read error, or a recording that holds no frame. docker/voyant_env.py refuses to start on it.
// period_ns is the median recorded spacing of the frames read (0 with fewer than two).

#include <algorithm>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cbindings/logging_utils_ffi.hpp>
#include <string>
#include <vector>
#include <voyant_playback.hpp>

namespace
{
std::string jsonString(const std::string &text)
{
  std::string out = "\"";
  for(const unsigned char c : text)
  {
    if(c == '"' || c == '\\')
    {
      out += '\\';
      out += static_cast<char>(c);
    }
    else if(c < 0x20 || c >= 0x7f)
    {
      char escaped[8];
      std::snprintf(escaped, sizeof(escaped), "\\u%04x", c);
      out += escaped;
    }
    else
    {
      out += static_cast<char>(c);
    }
  }
  return out + "\"";
}

int fail(const std::string &error)
{
  std::printf("{\"ok\": false, \"error\": %s}\n", jsonString(error).c_str());
  return 1;
}
} // namespace

int main(int argc, char **argv)
{
  if(argc < 2 || argc > 3)
  {
    std::fprintf(stderr, "usage: voyant_recording_probe FILE [MAX_FRAMES]\n");
    return 2;
  }
  const long max_frames = argc == 3 ? std::strtol(argv[2], nullptr, 10) : 20;
  if(max_frames < 1)
  {
    std::fprintf(stderr, "voyant_recording_probe: MAX_FRAMES must be at least 1\n");
    return 2;
  }
  voyant_log_init_c();

  VoyantPlayback player(0.0, false, false);
  if(!player.isValid())
  {
    return fail("cannot make the recording player: " + player.getLastError());
  }
  if(!player.openFile(argv[1]))
  {
    return fail(player.getLastError());
  }
  const std::string api_version = player.apiVersion();

  std::vector<int64_t> stamps;
  size_t points = 0;
  std::string device_id;
  bool carries_state = false;
  bool end_of_file = false;
  while(static_cast<long>(stamps.size()) < max_frames)
  {
    if(!player.nextFrame())
    {
      if(!player.getLastError().empty())
      {
        return fail("error reading frame " + std::to_string(stamps.size()) + ": " +
                    player.getLastError());
      }
      end_of_file = true;
      break;
    }
    const VoyantFrame &frame = player.currentFrame();
    if(stamps.empty())
    {
      points = frame.nPoints();
      device_id = frame.deviceId();
      carries_state = frame.carriesState();
    }
    stamps.push_back(frame.timestampSeconds() * INT64_C(1000000000) + frame.timestampNanoseconds());
  }
  if(stamps.empty())
  {
    return fail("the recording holds no frame");
  }

  std::vector<int64_t> gaps;
  for(size_t i = 1; i < stamps.size(); ++i)
  {
    gaps.push_back(stamps[i] - stamps[i - 1]);
  }
  std::sort(gaps.begin(), gaps.end());
  const int64_t period_ns = gaps.empty() ? 0 : gaps[gaps.size() / 2];

  std::fflush(stdout);
  std::printf("{\"ok\": true, \"api_version\": %s, \"frames_read\": %zu, \"end_of_file\": %s, "
              "\"points\": %zu, \"device_id\": %s, \"carries_state\": %s, \"first_stamp_ns\": %lld, "
              "\"last_stamp_ns\": %lld, \"period_ns\": %lld}\n",
              jsonString(api_version).c_str(),
              stamps.size(),
              end_of_file ? "true" : "false",
              points,
              jsonString(device_id).c_str(),
              carries_state ? "true" : "false",
              static_cast<long long>(stamps.front()),
              static_cast<long long>(stamps.back()),
              static_cast<long long>(period_ns));
  return 0;
}
