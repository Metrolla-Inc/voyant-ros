// Metrolla: recording playback of voyant_sensor_node (docs/METROLLA_DRIVER_CONTRACT.md,
// "Recording playback"). Not vendor code. Standard library only, so the unit tier compiles and
// runs it without ROS or voyant-api (tests/unit/cpp/recording_playback_test.cpp).
//
// Three parts:
//  - RecordingParams: the node parameters of a recording (all off by default: a live sensor).
//  - Pacer: when each frame of a recording is due on the host's clock, and the host-time stamp
//    of RECORDING_STAMPS=now. voyant-api's own playback pacing (VoyantPlayback's rate) sleeps
//    inside nextFrame() for the whole gap to the next frame, so a stop signal would wait for it,
//    and it cannot tell the node where a loop began; the node therefore reads as fast as the file
//    gives (rate 0) and paces here, by the frames' own start times, the same on both platforms.
//  - StateFile: RECORDING_STATE_FILE, written atomically (a temporary file in the same directory,
//    fsync, rename), so a reader sees the old or the new state, never a part.
#pragma once

#include <sys/stat.h>
#include <unistd.h>

#include <chrono>
#include <cstdint>
#include <cstdio>
#include <ctime>
#include <iostream>
#include <string>

namespace voyant_ros
{
namespace recording
{

/// The node's recording parameters (src/sensor_driver.cpp, getParams). `file` empty = live sensor.
struct RecordingParams
{
  std::string file;          // recording_file: a .vynt recording the node plays instead of a sensor
  bool loop = true;          // recording_loop: play it again from the start at its end
  bool stamp_now = true;     // recording_stamps "now" (host clock, recorded spacing) or "recorded"
  std::string state_file;    // recording_state_file: where the playback state is written ("" = no)
};

/// 2026-12-08T11:12:04Z (UTC, whole seconds); the contract script writes the same form.
inline std::string rfc3339Utc(std::time_t when)
{
  std::tm tm_utc{};
  gmtime_r(&when, &tm_utc);
  char text[32];
  std::strftime(text, sizeof(text), "%Y-%m-%dT%H:%M:%SZ", &tm_utc);
  return text;
}

/**
 * @brief Real-time pacing of a recording's frames and the host-time stamps of
 *        RECORDING_STAMPS=now.
 *
 * Frames are due at an anchor plus their recorded distance from the anchor frame, so the pace
 * does not drift with the time each frame takes to read and publish. The anchor moves (the frame
 * is due one frame period after the one before, the period being the last recorded spacing) when
 * the recorded time does not go forward (the loop seam, or a recording whose clock stepped back)
 * and when it jumps by more than kMaxGapNs (a paused recording is not waited out). It also moves
 * to "now" when reading has fallen more than kMaxLagNs behind, so a slow disk never ends in a
 * burst of clouds.
 */
class Pacer
{
public:
  using Clock = std::chrono::steady_clock;

  static constexpr int64_t kMaxGapNs = 1000000000;       // a longer recorded gap is not waited out
  static constexpr int64_t kMaxLagNs = 500000000;        // further behind than this: start again from now
  static constexpr int64_t kDefaultPeriodNs = 100000000; // before any spacing is known (10 Hz)

  struct Slot
  {
    Clock::time_point due; // when to publish the frame
    bool anchored;         // this frame started a new anchor (first frame, seam, gap or lag)
  };

  /// The frame with recorded start time `recorded_ns` (nanoseconds since the epoch), read at `now`.
  Slot next(int64_t recorded_ns, Clock::time_point now = Clock::now())
  {
    Slot slot{now, true};
    if(have_last_)
    {
      const int64_t delta = recorded_ns - last_recorded_ns_;
      if(delta > 0 && delta <= kMaxGapNs)
      {
        period_ns_ = delta;
        slot.due = anchor_due_ + std::chrono::nanoseconds(recorded_ns - anchor_recorded_ns_);
        slot.anchored = false;
        if(now - slot.due > std::chrono::nanoseconds(kMaxLagNs))
        {
          slot.due = now;
          slot.anchored = true;
        }
      }
      else
      {
        slot.due = last_due_ + std::chrono::nanoseconds(period_ns_);
        if(slot.due < now)
        {
          slot.due = now;
        }
      }
    }
    if(slot.anchored)
    {
      anchor_due_ = slot.due;
      anchor_recorded_ns_ = recorded_ns;
    }
    last_due_ = slot.due;
    last_recorded_ns_ = recorded_ns;
    have_last_ = true;
    return slot;
  }

  /**
   * @brief The stamp of RECORDING_STAMPS=now for the frame just returned by next(), taken when
   *        the frame is published (`wall_now_ns`: the host's clock, nanoseconds since the epoch).
   *
   * The host's time at the anchor frame plus the recorded distance from it: the recorded spacing
   * on the host's clock. Never earlier than or equal to the stamp before it, also across the loop
   * seam, and brought back to the host's clock when it has moved more than kMaxLagNs away from it
   * (the host's clock was stepped).
   */
  int64_t hostStamp(const Slot &slot, int64_t recorded_ns, int64_t wall_now_ns)
  {
    if(slot.anchored || !have_wall_)
    {
      wall_anchor_ns_ = wall_now_ns;
      wall_recorded_ns_ = recorded_ns;
      have_wall_ = true;
    }
    int64_t stamp = wall_anchor_ns_ + (recorded_ns - wall_recorded_ns_);
    const int64_t away = stamp > wall_now_ns ? stamp - wall_now_ns : wall_now_ns - stamp;
    if(away > kMaxLagNs)
    {
      wall_anchor_ns_ = wall_now_ns;
      wall_recorded_ns_ = recorded_ns;
      stamp = wall_now_ns;
    }
    if(have_stamp_ && stamp <= last_stamp_ns_)
    {
      stamp = last_stamp_ns_ + 1;
    }
    last_stamp_ns_ = stamp;
    have_stamp_ = true;
    return stamp;
  }

private:
  bool have_last_ = false;
  int64_t last_recorded_ns_ = 0;
  Clock::time_point last_due_{};
  Clock::time_point anchor_due_{};
  int64_t anchor_recorded_ns_ = 0;
  int64_t period_ns_ = kDefaultPeriodNs;
  bool have_wall_ = false;
  int64_t wall_anchor_ns_ = 0;
  int64_t wall_recorded_ns_ = 0;
  bool have_stamp_ = false;
  int64_t last_stamp_ns_ = 0;
};

/**
 * @brief RECORDING_STATE_FILE: {"state": "playing"|"ended", "loops_done": N, "started_at": "...",
 *        "ended_at": "..."} ("ended_at" only when ended).
 *
 * The contract script writes the first state ("playing", 0 loops) before the node starts and
 * refuses to start if it cannot; the node writes after each complete play, at most once a second
 * (a burst of short loops is written as one), and once at the end of a single play. A write that
 * fails later is reported once and never stops playback.
 */
class StateFile
{
public:
  using Clock = std::chrono::steady_clock;

  /// path "" writes nothing; started_at: the contract script's start time (else: now).
  StateFile(const std::string &path, const std::string &started_at)
      : path_(path)
      , started_at_(started_at.empty() ? rfc3339Utc(std::time(nullptr)) : started_at)
  {
  }

  /// `loops_done` complete plays so far; writes "playing" when the count is new and the last
  /// write is at least a second old. Call it again later (the node does, every frame) to flush.
  void playing(uint64_t loops_done, Clock::time_point now = Clock::now())
  {
    if(path_.empty() || ended_ || loops_done == written_loops_)
    {
      return;
    }
    if(wrote_once_ && now - last_write_ < std::chrono::seconds(1))
    {
      return;
    }
    write("playing", loops_done, "");
    written_loops_ = loops_done;
    last_write_ = now;
    wrote_once_ = true;
  }

  /// The end of a single play (RECORDING_LOOP=0): "ended", once.
  void ended(uint64_t loops_done, std::time_t when = std::time(nullptr))
  {
    if(ended_)
    {
      return;
    }
    ended_ = true;
    if(!path_.empty())
    {
      write("ended", loops_done, rfc3339Utc(when));
    }
  }

private:
  void write(const char *state, uint64_t loops_done, const std::string &ended_at)
  {
    std::string body = std::string("{\"state\": \"") + state +
                       "\", \"loops_done\": " + std::to_string(loops_done) +
                       ", \"started_at\": \"" + started_at_ + "\"";
    if(!ended_at.empty())
    {
      body += ", \"ended_at\": \"" + ended_at + "\"";
    }
    body += "}\n";
    const std::string::size_type slash = path_.rfind('/');
    const std::string dir = slash == std::string::npos ? "." : path_.substr(0, slash);
    const std::string base = slash == std::string::npos ? path_ : path_.substr(slash + 1);
    const std::string tmp = dir + "/." + base + "." + std::to_string(getpid()) + ".tmp";
    std::FILE *out = std::fopen(tmp.c_str(), "w");
    bool ok = out != nullptr;
    if(ok)
    {
      ok = std::fwrite(body.data(), 1, body.size(), out) == body.size();
      ok = std::fflush(out) == 0 && ok;
      ok = fsync(fileno(out)) == 0 && ok;
      ok = std::fclose(out) == 0 && ok;
    }
    ok = ok && chmod(tmp.c_str(), 0644) == 0 && std::rename(tmp.c_str(), path_.c_str()) == 0;
    if(!ok)
    {
      std::remove(tmp.c_str());
      if(!warned_)
      {
        std::cerr << "voyant-driver: cannot write the recording state file " << path_ << std::endl;
        warned_ = true;
      }
    }
  }

  std::string path_;
  std::string started_at_;
  uint64_t written_loops_ = 0;
  bool wrote_once_ = false;
  bool ended_ = false;
  bool warned_ = false;
  Clock::time_point last_write_{};
};

} // namespace recording
} // namespace voyant_ros
