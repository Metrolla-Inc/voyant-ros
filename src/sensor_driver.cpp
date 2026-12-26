// Copyright (c) 2024-2025 Voyant Photonics, Inc.
//
// This example code is licensed under the MIT License.
// See the LICENSE file in the repository root for full license text.

#include "voyant_ros/sensor_driver.hpp"
#include <chrono>
#include <csignal>
#include <thread>

namespace voyant_ros
{

VoyantSensorDriver::VoyantSensorDriver()
    : Node("voyant_sensor_node")
{
  // ToDo: Write a sensor defined QoS profile
  getParams();
  // A recording (Metrolla, recording_file set) is played without a sensor: no client is made.
  const bool from_recording = !recording_.file.empty();
  if(!from_recording)
  {
    initialize();
  }
  // Note: Changing the default point cloud topic name will break the `voyant_foxglove_cfg.json`
  // file, but you can always remap the topic name or visualize the point cloud using different
  // config file in Foxglove or RViz.
  points_pub = this->create_publisher<sensor_msgs::msg::PointCloud2>("point_cloud", 100);

  // Latched publisher for static metadata
  auto metadata_qos = rclcpp::QoS(rclcpp::KeepLast(1))
                          .durability(rclcpp::DurabilityPolicy::TransientLocal)
                          .reliability(rclcpp::ReliabilityPolicy::Reliable);

  metadata_pub =
      this->create_publisher<voyant_ros::msg::VoyantDeviceMetadata>("device_metadata", metadata_qos);

  if(from_recording)
  {
    playRecording();
  }
  else
  {
    publishPointCloud();
  }
}

VoyantSensorDriver::~VoyantSensorDriver()
{
  RCLCPP_INFO(get_logger(), "[+] Shutting down the node");
  if(client_)
  {
    client_->stop();
  }
  rclcpp::shutdown();
}

namespace
{
/// Map the `stream_transport` parameter string to the SDK enum. Unknown values fall back to
/// unicast (the default, in which the sensor replies only to this client) with a warning.
StreamTransport parseStreamTransport(const std::string &value, const rclcpp::Logger &logger)
{
  if(value == "multicast")
  {
    return StreamTransport::Multicast;
  }
  if(value != "unicast")
  {
    RCLCPP_WARN(logger, "[!] Unknown stream_transport '%s'; falling back to unicast", value.c_str());
  }
  return StreamTransport::Unicast;
}
} // namespace

void VoyantSensorDriver::getParams()
{
  this->declare_parameter<std::string>("binding_address", "0.0.0.0:5678");
  this->declare_parameter<std::string>("multicast_group", "239.255.48.84");
  this->declare_parameter<std::string>("interface_address", "192.168.1.100");
  // The sensor's register port (SDL, time sync, push destination); voyant-api's own default
  // when unset. The vendor's node never set it, so it could only drive a Carbon at that address
  // (Metrolla).
  this->declare_parameter<std::string>("fpga_target_address", "192.168.1.128:1234");
  this->declare_parameter<std::string>("stream_transport", "unicast");
  this->declare_parameter<bool>("observer_only", false);
  this->declare_parameter<bool>("diagnostic_mode", false);
  this->declare_parameter<int>("timestamp_mode", 0); // Default to TIME_FROM_SENSOR (0)
  this->declare_parameter<std::string>("frame_id", "voyant_sensor");

  config_.binding_address = this->get_parameter("binding_address").as_string();
  config_.multicast_group = this->get_parameter("multicast_group").as_string();
  config_.interface_address = this->get_parameter("interface_address").as_string();
  config_.fpga_target_address = this->get_parameter("fpga_target_address").as_string();
  config_.stream_transport = this->get_parameter("stream_transport").as_string();
  config_.observer_only = this->get_parameter("observer_only").as_bool();
  config_.diagnostic_mode = this->get_parameter("diagnostic_mode").as_bool();
  config_.timestamp_mode = this->get_parameter("timestamp_mode").as_int();
  config_.lidar_frame_id = this->get_parameter("frame_id").as_string();

  // Recording playback (Metrolla; docs/METROLLA_DRIVER_CONTRACT.md). All off by default: with
  // recording_file empty the node receives a sensor exactly as before.
  this->declare_parameter<std::string>("recording_file", "");
  this->declare_parameter<bool>("recording_loop", true);
  this->declare_parameter<std::string>("recording_stamps", "now");
  this->declare_parameter<std::string>("recording_state_file", "");
  recording_.file = this->get_parameter("recording_file").as_string();
  recording_.loop = this->get_parameter("recording_loop").as_bool();
  const std::string stamps = this->get_parameter("recording_stamps").as_string();
  if(stamps != "now" && stamps != "recorded")
  {
    throw std::runtime_error("recording_stamps '" + stamps + "' is not now or recorded");
  }
  recording_.stamp_now = stamps == "now";
  recording_.state_file = this->get_parameter("recording_state_file").as_string();
}

void VoyantSensorDriver::initialize()
{
  RCLCPP_INFO(get_logger(), "[+] Initializing Voyant Sensor Driver");
  CarbonClient::setupSignalHandling(SIGINT);
  CarbonClient::setupSignalHandling(SIGTERM); // docker stop / systemd stop (Metrolla)

  // Try to connect to the sensor
  try
  {
    RCLCPP_INFO(get_logger(),
                "[+] Connecting to sensor: %s (receiving on %s)",
                config_.fpga_target_address.c_str(),
                config_.binding_address.c_str());

    CarbonConfig carbon_cfg;
    carbon_cfg.setBindAddr(config_.binding_address)
        .setGroupAddr(config_.multicast_group)
        .setInterfaceAddr(config_.interface_address)
        .setFpgaTargetAddr(config_.fpga_target_address)
        .setStreamTransport(parseStreamTransport(config_.stream_transport, get_logger()))
        .setObserverOnly(config_.observer_only)
        .setDiagnosticMode(config_.diagnostic_mode);

    client_ = std::make_shared<CarbonClient>(carbon_cfg);

    if(!client_->start())
    {
      throw std::runtime_error("Failed to start the Carbon client (port already bound, "
                               "invalid interface_address, or sensor unreachable)");
    }

    while(client_->isRunning() && !CarbonClient::isTerminated() && rclcpp::ok())
    {
      if(auto frame = client_->tryReceiveFrame())
      {
        RCLCPP_INFO(get_logger(), "[+] Connected to sensor: %s", frame->deviceId().c_str());

        return; // Successful connection
      }
      // Wait for the sensor without spinning a core.
      std::this_thread::sleep_for(std::chrono::milliseconds(10));
    }
    if(!CarbonClient::isTerminated() && rclcpp::ok())
    {
      throw std::runtime_error("[-] Sensor connection failed: the Carbon client stopped");
    }
    RCLCPP_INFO(get_logger(), "[+] Stopped before the first frame arrived");
  }
  catch(const std::exception &e)
  {
    RCLCPP_ERROR(get_logger(), "[-] Connection failed: %s", e.what());
    throw; // main exits 1: a driver that cannot receive must not look healthy
  }
}

sensor_msgs::msg::PointCloud2 VoyantSensorDriver::pointDatatoRosMsg(const VoyantFrame &frame)
{
  return convertFrameToPointCloud2(frame, config_);
}

void VoyantSensorDriver::publishPointCloud()
{
  bool published_metadata = false;
  while(rclcpp::ok() && client_->isRunning() && !CarbonClient::isTerminated())
  {
    bool frame_received = false;
    try
    {
      if(auto frame = client_->tryReceiveFrame())
      {
        sensor_msgs::msg::PointCloud2 cloud_msg = this->pointDatatoRosMsg(*frame);
        points_pub->publish(cloud_msg);
        frame_received = true;
        if(!published_metadata)
        {
          // Create and publish static metadata message
          voyant_ros::msg::VoyantDeviceMetadata metadata = deviceMetadataFromFrame(*frame, config_);
          metadata.header.stamp = this->now();

          metadata_pub->publish(metadata);
          RCLCPP_INFO(get_logger(),
                      "Published static metadata for device: %s (firmware %s, HDL %s; API %s, "
                      "interface contract %s)",
                      metadata.device_id.c_str(),
                      metadata.firmware_version.c_str(),
                      metadata.hdl_version.c_str(),
                      metadata.api_version.c_str(),
                      metadata.interface_contract_version.c_str());
          published_metadata = true;
        }
      }
    }
    catch(const std::exception &e)
    {
      RCLCPP_ERROR(get_logger(), "[-] Error: %s", e.what());
      throw; // main exits 1 (the vendor's node shut ROS down and exited 0) (Metrolla)
    }
    // sleep for some time to avoid busy looping, but sleep less when we are actively receiving frames
    std::this_thread::sleep_for(std::chrono::milliseconds(frame_received ? 1 : 10));
  }
  // The client stopped by itself (not a stop signal): exit 1, not a silent 0 (Metrolla).
  if(!client_->isRunning() && !CarbonClient::isTerminated() && rclcpp::ok())
  {
    throw std::runtime_error("the Carbon client stopped receiving");
  }
}

} // namespace voyant_ros
