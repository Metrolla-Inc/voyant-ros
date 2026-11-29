// Metrolla implementation of voyant-api's CarbonClient and its two free functions
// (voyant_api/carbon_client.hpp, SDK 1.0.1), written from the shipped headers and their
// documentation only: each member forwards to the carbon_client_* entry point of
// carbon_client_ffi.hpp that its documentation names. See voyant-sdk-shim/README.md.

#include <carbon_client.hpp>

#include <stdexcept>
#include <string>
#include <vector>

volatile std::sig_atomic_t CarbonClient::terminated_ = 0;

CarbonClient::CarbonClient(const CarbonConfig& config)
    : handle_(carbon_client_new(config.cfg_))  // the config is cloned by the FFI
{
    if (handle_ == nullptr)
    {
        throw std::runtime_error("CarbonClient: carbon_client_new() failed");
    }
}

CarbonClient::~CarbonClient()
{
    carbon_client_free(handle_);  // stops the client if running; safe with null
}

bool CarbonClient::start()
{
    return carbon_client_start(handle_);
}

void CarbonClient::stop()
{
    carbon_client_stop(handle_);
}

bool CarbonClient::isRunning() const
{
    return carbon_client_is_running(handle_);
}

std::optional<VoyantFrame> CarbonClient::tryReceiveFrame()
{
    if (!carbon_client_try_receive_frame(handle_))
    {
        return std::nullopt;
    }
    VoyantFrame frame;
    frame.meta_ = carbon_client_frame_meta(handle_);
    frame.points_.resize(frame.meta_.n_points);
    const int64_t copied = carbon_client_frame_points(handle_, frame.points_.data(), frame.points_.size());
    if (copied < 0)
    {
        return std::nullopt;
    }
    frame.points_.resize(static_cast<size_t>(copied));
    frame.meta_.n_points = frame.points_.size();
    return frame;
}

SensorState CarbonClient::getSensorState() const
{
    SensorState state{};
    carbon_client_get_sensor_state(handle_, &state);
    return state;
}

TimeSyncState CarbonClient::getTimeSyncState() const
{
    TimeSyncState state{};
    carbon_client_get_time_sync_state(handle_, &state);
    return state;
}

SdlStatus CarbonClient::sendSdl(const SdlCommandParams& cmd)
{
    return static_cast<SdlStatus>(carbon_client_send_sdl(handle_, &cmd));
}

SdlStatus CarbonClient::pollSdl()
{
    return static_cast<SdlStatus>(carbon_client_poll_sdl(handle_));
}

SdlStatus CarbonClient::sendSdlBlocking(const SdlCommandParams& cmd)
{
    return static_cast<SdlStatus>(carbon_client_send_sdl_blocking(handle_, &cmd));
}

bool CarbonClient::waitForHeartbeat()
{
    return carbon_client_wait_for_heartbeat(handle_);
}

bool CarbonClient::ensureIdleForCalibration()
{
    return carbon_client_ensure_idle_for_calibration(handle_);
}

bool CarbonClient::applyDefaultBackgroundNoise()
{
    return carbon_client_apply_default_background_noise(handle_);
}

bool CarbonClient::refineBackgroundNoise(uint32_t iterations)
{
    return carbon_client_refine_background_noise(handle_, iterations);
}

bool CarbonClient::startDiagnosticCapture(const std::string& path, bool overwrite)
{
    return carbon_client_start_diagnostic_capture(handle_, path.c_str(), overwrite);
}

void CarbonClient::stopDiagnosticCapture()
{
    carbon_client_stop_diagnostic_capture(handle_);
}

bool CarbonClient::isDiagnosticCapturing() const
{
    return carbon_client_is_diagnostic_capturing(handle_);
}

std::string CarbonClient::diagnosticCaptureError() const
{
    // The FFI returns the reason's length (0: none); grow the buffer until it fits.
    std::vector<char> buf(256, '\0');
    for (;;)
    {
        const uintptr_t n = carbon_client_diagnostic_capture_error(handle_, buf.data(), buf.size());
        if (n == 0)
        {
            return {};
        }
        if (n < buf.size())
        {
            return std::string(buf.data(), n);
        }
        buf.assign(n + 1, '\0');
    }
}

void CarbonClient::signalHandler(int)
{
    terminated_ = 1;
}

void CarbonClient::setupSignalHandling(int signal)
{
    std::signal(signal, CarbonClient::signalHandler);
}

bool CarbonClient::isTerminated()
{
    return terminated_ != 0;
}

void CarbonClient::resetTerminationFlag()
{
    terminated_ = 0;
}

SdlCommandParams toSdlCommand(const SensorState& state)
{
    SdlCommandParams out{};
    if (sensor_state_to_sdl_command(&state, &out) != 0)
    {
        throw std::runtime_error("toSdlCommand: the sensor state holds values that cannot be sent "
                                 "(Unknown device_state or ramp_length, or a value out of range)");
    }
    return out;
}

SdlCommandParams makeLinescanCommand(SdlState reqState, float rampBandwidthGhz, float hfovCenterDeg)
{
    // A static line: HFOV pinned to 0 (carbon_client.hpp). The firmware fixes the line rate, so
    // the command carries no frame rate. ramp_length is read-only and ignored when sending; it is
    // filled with 2, the firmware-fixed ramp code that Voyant's wrapper fills (observed, black box).
    SdlCommandParams cmd{};
    cmd.req_state          = static_cast<uint8_t>(reqState);
    cmd.hfov_deg           = 0.0f;
    cmd.hfov_center_deg    = hfovCenterDeg;
    cmd.frame_rate_fps     = 0.0f;
    cmd.ramp_bandwidth_ghz = rampBandwidthGhz;
    cmd.ramp_length        = 2;
    return cmd;
}
