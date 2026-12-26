// Metrolla: voyant_sensor_node's file mode (docs/METROLLA_DRIVER_CONTRACT.md, "Recording
// playback"). Not vendor code.
//
// With the node parameter recording_file set, the node plays that .vynt recording instead of
// receiving a sensor: no CarbonClient is made (no socket, nothing sent to a sensor), the frames
// come from voyant-api's VoyantPlayback, and each one is published through the same conversion
// as a live frame (convertFrameToPointCloud2, deviceMetadataFromFrame), on the same publishers.

#include "voyant_ros/sensor_driver.hpp"
#include <algorithm>
#include <chrono>
#include <csignal>
#include <cstdlib>
#include <stdexcept>
#include <string>
#include <thread>
#include <voyant_playback.hpp>

namespace voyant_ros
{

namespace
{
using recording::Pacer;
using recording::StateFile;

constexpr int64_t kNsPerSecond = 1000000000;

/// A stop signal (SIGINT, SIGTERM: CarbonClient's flag, set without a client) or a ROS shutdown.
bool stopRequested() { return CarbonClient::isTerminated() || !rclcpp::ok(); }

/// Wait until `due` in steps of at most 50 ms; false when a stop was requested meanwhile.
bool waitUntil(Pacer::Clock::time_point due)
{
  while(!stopRequested())
  {
    const auto left = due - Pacer::Clock::now();
    if(left <= Pacer::Clock::duration::zero())
    {
      return true;
    }
    std::this_thread::sleep_for(std::min<Pacer::Clock::duration>(left, std::chrono::milliseconds(50)));
  }
  return false;
}

int64_t wallNowNs()
{
  return std::chrono::duration_cast<std::chrono::nanoseconds>(
             std::chrono::system_clock::now().time_since_epoch())
      .count();
}
} // namespace

void VoyantSensorDriver::playRecording()
{
  const recording::RecordingParams &rec = recording_;
  CarbonClient::setupSignalHandling(SIGINT);
  CarbonClient::setupSignalHandling(SIGTERM);

  // Rate 0: the library reads as fast as the file gives; the node paces (recording_playback.hpp).
  // The library rewinds at the end of the file when looping and counts the complete plays.
  VoyantPlayback player(0.0, rec.loop, config_.diagnostic_mode);
  if(!player.isValid())
  {
    throw std::runtime_error("cannot make the recording player: " + player.getLastError());
  }
  if(!player.openFile(rec.file))
  {
    throw std::runtime_error("cannot play recording_file " + rec.file + ": " + player.getLastError());
  }
  RCLCPP_INFO(get_logger(),
              "[+] Playing recording %s (written by voyant-api %s; %s; stamps: %s); no sensor is "
              "contacted",
              rec.file.c_str(),
              player.apiVersion().c_str(),
              rec.loop ? "in a loop" : "once",
              rec.stamp_now ? "host time, recorded spacing" : "recorded time");

  const char *started_at = std::getenv("METROLLA_RECORDING_STARTED_AT");
  StateFile state(rec.state_file, started_at != nullptr ? started_at : "");
  Pacer pacer;
  // The frame's own (recorded) start time is the stamp; "now" replaces it below.
  SensorParams convert = config_;
  convert.timestamp_mode = static_cast<int>(TimestampMode::TIME_FROM_SENSOR);

  bool published_metadata = false;
  uint64_t frames = 0;
  size_t loops_done = 0;
  auto last_loop_log = Pacer::Clock::now() - std::chrono::hours(1);
  bool stopped = false;

  while(!(stopped = stopRequested()))
  {
    if(!player.nextFrame())
    {
      const std::string error = player.getLastError();
      if(!error.empty())
      {
        throw std::runtime_error("error reading recording_file " + rec.file + " after " +
                                 std::to_string(frames) + " frames: " + error);
      }
      if(frames == 0)
      {
        throw std::runtime_error("recording_file " + rec.file + " holds no frame");
      }
      break; // the end of the file: a single play (a loop rewinds inside nextFrame)
    }
    const VoyantFrame &frame = player.currentFrame();

    if(player.getLoopsCompleted() != loops_done)
    {
      loops_done = player.getLoopsCompleted();
      const auto now = Pacer::Clock::now();
      if(now - last_loop_log >= std::chrono::seconds(60))
      {
        RCLCPP_INFO(get_logger(),
                    "[+] Recording played %zu time(s), %llu frames so far",
                    loops_done,
                    static_cast<unsigned long long>(frames));
        last_loop_log = now;
      }
    }
    state.playing(loops_done);

    const int64_t recorded_ns =
        frame.timestampSeconds() * kNsPerSecond + frame.timestampNanoseconds();
    const Pacer::Slot slot = pacer.next(recorded_ns);
    if(!waitUntil(slot.due))
    {
      stopped = true;
      break;
    }

    sensor_msgs::msg::PointCloud2 cloud_msg = convertFrameToPointCloud2(frame, convert);
    if(rec.stamp_now)
    {
      const int64_t stamp = pacer.hostStamp(slot, recorded_ns, wallNowNs());
      cloud_msg.header.stamp.sec = static_cast<int32_t>(stamp / kNsPerSecond);
      cloud_msg.header.stamp.nanosec = static_cast<uint32_t>(stamp % kNsPerSecond);
    }
    points_pub->publish(cloud_msg);
    ++frames;

    if(!published_metadata)
    {
      // As live: once, latched. recording_api_version names the voyant-api that wrote the file
      // (empty for a live sensor), as voyant_bin_to_mcap writes it.
      voyant_ros::msg::VoyantDeviceMetadata metadata = deviceMetadataFromFrame(frame, config_);
      metadata.header.stamp = this->now();
      metadata.recording_api_version = player.apiVersion();
      metadata_pub->publish(metadata);
      RCLCPP_INFO(get_logger(),
                  "Published static metadata for device: %s (firmware %s, HDL %s; API %s, "
                  "interface contract %s; recording written by API %s)",
                  metadata.device_id.c_str(),
                  metadata.firmware_version.c_str(),
                  metadata.hdl_version.c_str(),
                  metadata.api_version.c_str(),
                  metadata.interface_contract_version.c_str(),
                  metadata.recording_api_version.c_str());
      published_metadata = true;
    }
  }
  if(stopped)
  {
    return;
  }

  // A single play ended (RECORDING_LOOP=0). The node stays up and publishes nothing: if it
  // exited, a restart policy would play the file again.
  state.ended(1);
  std::cerr << "recording ended (played once)" << std::endl;
  RCLCPP_INFO(get_logger(),
              "[+] %llu frames published; staying up and idle until stopped",
              static_cast<unsigned long long>(frames));
  while(!stopRequested())
  {
    std::this_thread::sleep_for(std::chrono::milliseconds(100));
  }
}

} // namespace voyant_ros
