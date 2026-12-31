"""Constants for the OPPO Health (OPPO 健康) integration."""

DOMAIN = "oppo_health"

CONF_TOKEN = "token"
CONF_DEVICE_ID = "device_id"
CONF_SCAN_INTERVAL = "scan_interval"

DEFAULT_SCAN_INTERVAL = 1800  # 30 分钟
MIN_SCAN_INTERVAL = 120
MAX_SCAN_INTERVAL = 7200

# 版本列表回看窗口（天）：轮询时只拉最近 N 天的版本变更
LOOKBACK_DAYS = 3
