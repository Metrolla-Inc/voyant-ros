// Unit tier: the pacer and the state-file writer of the node's file mode
// (include/voyant_ros/recording_playback.hpp), without ROS or voyant-api. Driven by
// tests/unit/test_recording_state.py, which reads the lines this prints.
//
//   recording_playback_test STATE_FILE
#include "voyant_ros/recording_playback.hpp"

#include <cinttypes>
#include <fstream>
#include <iterator>

using voyant_ros::recording::Pacer;
using voyant_ros::recording::StateFile;

namespace
{
constexpr int64_t kMs = 1000000;
constexpr int64_t kSecond = 1000000000;

std::string slurp(const std::string &path)
{
  std::ifstream in(path);
  std::string text((std::istreambuf_iterator<char>(in)), std::istreambuf_iterator<char>());
  while(!text.empty() && text.back() == '\n')
  {
    text.pop_back();
  }
  return text.empty() ? "none" : text;
}

int64_t ms(Pacer::Clock::duration d)
{
  return std::chrono::duration_cast<std::chrono::milliseconds>(d).count();
}
} // namespace

int main(int argc, char **argv)
{
  if(argc != 2)
  {
    return 2;
  }
  const std::string path = argv[1];
  const Pacer::Clock::time_point t0 = Pacer::Clock::now();
  const int64_t rec0 = 1700000000 * kSecond; // the recording's own clock
  const int64_t wall0 = 1800000000 * kSecond; // the host's clock

  // ---- pacing: a 10 Hz recording read instantly is due every 0.1 s --------------------------
  {
    Pacer pacer;
    std::printf("paced-ms");
    for(int i = 0; i < 6; ++i)
    {
      const Pacer::Slot slot = pacer.next(rec0 + i * 100 * kMs, t0);
      std::printf(" %" PRId64 "%s", ms(slot.due - t0), slot.anchored ? "a" : "");
    }
    std::printf("\n");
    // The loop seam (time goes back to the first frame): one frame period after the last frame.
    Pacer::Slot seam = pacer.next(rec0, t0 + std::chrono::milliseconds(500));
    std::printf("seam-ms %" PRId64 "%s\n", ms(seam.due - t0), seam.anchored ? "a" : "");
    Pacer::Slot after = pacer.next(rec0 + 100 * kMs, t0 + std::chrono::milliseconds(600));
    std::printf("after-seam-ms %" PRId64 "%s\n", ms(after.due - t0), after.anchored ? "a" : "");
    // A recorded gap of 30 s (a paused recording) is not waited out.
    Pacer::Slot gap = pacer.next(rec0 + 30 * kSecond, t0 + std::chrono::milliseconds(700));
    std::printf("gap-ms %" PRId64 "%s\n", ms(gap.due - t0), gap.anchored ? "a" : "");
    // Reading fell 2 s behind: the frame is due now, not in the past (no burst afterwards).
    Pacer::Slot late = pacer.next(rec0 + 30 * kSecond + 100 * kMs, t0 + std::chrono::milliseconds(2900));
    std::printf("late-ms %" PRId64 "%s\n", ms(late.due - t0), late.anchored ? "a" : "");
    Pacer::Slot next = pacer.next(rec0 + 30 * kSecond + 200 * kMs, t0 + std::chrono::milliseconds(2901));
    std::printf("after-late-ms %" PRId64 "%s\n", ms(next.due - t0), next.anchored ? "a" : "");
  }

  // ---- 25 Hz: the seam uses the recording's own spacing, not 0.1 s ---------------------------
  {
    Pacer pacer;
    pacer.next(rec0, t0);
    pacer.next(rec0 + 40 * kMs, t0);
    Pacer::Slot seam = pacer.next(rec0, t0 + std::chrono::milliseconds(40));
    std::printf("seam-25hz-ms %" PRId64 "\n", ms(seam.due - t0));
  }

  // ---- RECORDING_STAMPS=now: the host's clock, the recorded spacing, never backwards ---------
  {
    Pacer pacer;
    std::printf("host-stamps");
    int64_t last = 0;
    bool forward = true;
    // Two plays of three frames, each published exactly when due (wall = wall0 + due - t0).
    for(int loop = 0; loop < 2; ++loop)
    {
      for(int i = 0; i < 3; ++i)
      {
        const int64_t rec = rec0 + i * 100 * kMs;
        const Pacer::Slot slot = pacer.next(rec, t0 + std::chrono::milliseconds(loop * 300));
        const int64_t wall =
            wall0 + std::chrono::duration_cast<std::chrono::nanoseconds>(slot.due - t0).count();
        const int64_t stamp = pacer.hostStamp(slot, rec, wall);
        std::printf(" %" PRId64, (stamp - wall0) / kMs);
        forward = forward && stamp > last;
        last = stamp;
      }
    }
    std::printf("\nhost-stamps-forward %d\n", forward ? 1 : 0);
    // The host's clock is stepped back 10 s: stamps still never go backwards.
    Pacer::Slot slot = pacer.next(rec0 + 300 * kMs, t0 + std::chrono::milliseconds(600));
    const int64_t stepped = pacer.hostStamp(slot, rec0 + 300 * kMs, wall0 - 10 * kSecond);
    std::printf("clock-stepped-back %d\n", stepped > last ? 1 : 0);
    // ... and forward 10 s: the stamp follows the host's clock again.
    slot = pacer.next(rec0 + 400 * kMs, t0 + std::chrono::milliseconds(700));
    const int64_t jumped = pacer.hostStamp(slot, rec0 + 400 * kMs, wall0 + 10 * kSecond);
    std::printf("clock-stepped-forward-ms %" PRId64 "\n", (jumped - wall0) / kMs);
  }

  // ---- the state file ------------------------------------------------------------------------
  {
    StateFile state(path, "2026-12-08T11:12:04Z");
    const StateFile::Clock::time_point s0 = StateFile::Clock::now();
    state.playing(0, s0);
    std::printf("no-loop-yet %s\n", slurp(path).c_str());
    state.playing(1, s0);
    std::printf("after-loop-1 %s\n", slurp(path).c_str());
    state.playing(2, s0 + std::chrono::milliseconds(300));
    std::printf("rate-limited %s\n", slurp(path).c_str());
    state.playing(3, s0 + std::chrono::milliseconds(1100));
    std::printf("after-a-second %s\n", slurp(path).c_str());
    state.ended(4, 1796728324); // 2026-12-08T11:12:04Z
    std::printf("ended %s\n", slurp(path).c_str());
    state.playing(9, s0 + std::chrono::seconds(10));
    state.ended(9);
    std::printf("still-ended %s\n", slurp(path).c_str());
  }
  std::printf("rfc3339 %s\n", voyant_ros::recording::rfc3339Utc(0).c_str());

  // A state file that cannot be written is reported once and never stops playback.
  {
    StateFile nowhere("/nonexistent-directory/east.json", "");
    nowhere.playing(1);
    nowhere.ended(1);
    std::printf("unwritable ok\n");
  }
  // No path: nothing is written.
  {
    StateFile none("", "");
    none.playing(1);
    none.ended(1);
    std::printf("no-path ok\n");
  }
  return 0;
}
