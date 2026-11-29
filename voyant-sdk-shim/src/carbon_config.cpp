// Metrolla implementation of voyant-api's CarbonConfig (voyant_api/carbon_config.hpp, SDK 1.0.1),
// written from the shipped headers and their documentation only. Every setter forwards to the
// matching carbon_config_set_* entry point of carbon_client_ffi.hpp and returns *this.
// See voyant-sdk-shim/README.md for why this exists (the arm64 voyant-api-dev package ships this
// library built for x86-64).

#include <carbon_config.hpp>

#include <stdexcept>

CarbonConfig::CarbonConfig()
    : cfg_(carbon_config_new())
{
    if (cfg_ == nullptr)
    {
        throw std::runtime_error("CarbonConfig: carbon_config_new() failed");
    }
}

CarbonConfig::CarbonConfig(CarbonConfigC* raw)
    : cfg_(raw)
{
}

CarbonConfig::~CarbonConfig()
{
    carbon_config_free(cfg_);  // safe with null (carbon_client_ffi.hpp)
}

std::unique_ptr<CarbonConfig> CarbonConfig::fromJson(const std::string& path)
{
    CarbonConfigC* raw = carbon_config_from_json(path.c_str());
    if (raw == nullptr)
    {
        return nullptr;  // "Returns nullptr on failure" (carbon_config.hpp)
    }
    return std::unique_ptr<CarbonConfig>(new CarbonConfig(raw));
}

#define SHIM_SET(Method, Type, ffi)          \
    CarbonConfig& CarbonConfig::Method(Type v) \
    {                                          \
        ffi(cfg_, v);                          \
        return *this;                          \
    }

#define SHIM_SET_STR(Method, ffi)                           \
    CarbonConfig& CarbonConfig::Method(const std::string& v) \
    {                                                        \
        ffi(cfg_, v.c_str());                                \
        return *this;                                        \
    }

// Connection
SHIM_SET_STR(setBindAddr, carbon_config_set_bind_addr)
SHIM_SET_STR(setGroupAddr, carbon_config_set_group_addr)
SHIM_SET_STR(setInterfaceAddr, carbon_config_set_interface_addr)
SHIM_SET(setObserverOnly, bool, carbon_config_set_observer_only)
SHIM_SET(setStreamTransport, StreamTransport, carbon_config_set_stream_transport)
// Receiver
SHIM_SET(setUseMsgTimestamp, bool, carbon_config_set_use_msg_timestamp)
SHIM_SET(setBatchSize, size_t, carbon_config_set_batch_size)
SHIM_SET(setRecvBufferSize, size_t, carbon_config_set_recv_buffer_size)
SHIM_SET(setReceiverChannelCapacity, size_t, carbon_config_set_receiver_channel_capacity)
// DSP
SHIM_SET(setVelCorrFactor, float, carbon_config_set_vel_corr_factor)
SHIM_SET(setBandwidthHz, float, carbon_config_set_bandwidth_hz)
SHIM_SET(setElevationFovDeg, float, carbon_config_set_elevation_fov_deg)
// Peak combiner
SHIM_SET(setPeakCombineTwinOnly, bool, carbon_config_set_peak_combine_twin_only)
SHIM_SET(setPeakCombineClusterMinSize, size_t, carbon_config_set_peak_combine_cluster_min_size)
SHIM_SET(setPeakCombineBeatThreshHz, float, carbon_config_set_peak_combine_beat_thresh_hz)
SHIM_SET(setPeakCombineBeatOutlierRemoval, bool, carbon_config_set_peak_combine_beat_outlier_removal)
SHIM_SET(setPeakCombineSnrPreThresholdEnabled, bool, carbon_config_set_peak_combine_snr_pre_threshold_enabled)
SHIM_SET(setPeakCombineSnrPreThresholdMaxDb, float, carbon_config_set_peak_combine_snr_pre_threshold_max_db)
SHIM_SET(setPeakCombineSnrPreThresholdMinDb, float, carbon_config_set_peak_combine_snr_pre_threshold_min_db)
SHIM_SET(setPeakCombineSnrPreThresholdSlopeDbPerHz, float, carbon_config_set_peak_combine_snr_pre_threshold_slope_db_per_hz)
// RD outlier
SHIM_SET(setRdOutlierRangeThreshMinM, float, carbon_config_set_rd_outlier_range_thresh_min_m)
SHIM_SET(setRdOutlierRangeThreshMaxM, float, carbon_config_set_rd_outlier_range_thresh_max_m)
SHIM_SET(setRdOutlierDopplerThreshMinMps, float, carbon_config_set_rd_outlier_doppler_thresh_min_mps)
SHIM_SET(setRdOutlierDopplerThreshMaxMps, float, carbon_config_set_rd_outlier_doppler_thresh_max_mps)
SHIM_SET(setRdOutlierRefRangeM, float, carbon_config_set_rd_outlier_ref_range_m)
// Frame assembler
SHIM_SET(setDiagnosticMode, bool, carbon_config_set_diagnostic_mode)
// Geometric bounds
SHIM_SET(setRangeMin, float, carbon_config_set_range_min)
SHIM_SET(setRangeMax, float, carbon_config_set_range_max)
SHIM_SET(setDopplerMin, float, carbon_config_set_doppler_min)
SHIM_SET(setDopplerMax, float, carbon_config_set_doppler_max)
SHIM_SET(setAzimuthDegMin, float, carbon_config_set_azimuth_deg_min)
SHIM_SET(setAzimuthDegMax, float, carbon_config_set_azimuth_deg_max)
SHIM_SET(setElevationDegMin, float, carbon_config_set_elevation_deg_min)
SHIM_SET(setElevationDegMax, float, carbon_config_set_elevation_deg_max)
// Spatial outlier filter
SHIM_SET(setSpatialFilterEnabled, bool, carbon_config_set_spatial_filter_enabled)
SHIM_SET(setSpatialMinValidNeighbors, uint8_t, carbon_config_set_spatial_min_valid_neighbors)
SHIM_SET(setSpatialPointClusterSize, uint8_t, carbon_config_set_spatial_point_cluster_size)
SHIM_SET(setSpatialSupportThreshold, float, carbon_config_set_spatial_support_threshold)
// Eval
SHIM_SET(setEvalMode, bool, carbon_config_set_eval_mode)
SHIM_SET_STR(setReportDir, carbon_config_set_report_dir)
// SDL
SHIM_SET_STR(setFpgaTargetAddr, carbon_config_set_fpga_target_addr)
SHIM_SET(setSdlTimeoutSec, float, carbon_config_set_sdl_timeout_sec)
SHIM_SET(setSdlMaxRetries, uint8_t, carbon_config_set_sdl_max_retries)

#undef SHIM_SET
#undef SHIM_SET_STR
