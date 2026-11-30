import logging
import os
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional
import httpx

logger = logging.getLogger(__name__)


def _format_reset_time(reset_ts: Any) -> str:
    if not reset_ts:
        return "N/A"
    try:
        if isinstance(reset_ts, (int, float)) or (isinstance(reset_ts, str) and reset_ts.isdigit()):
            dt = datetime.fromtimestamp(int(reset_ts), tz=timezone.utc).astimezone()
        elif isinstance(reset_ts, datetime):
            dt = (reset_ts if reset_ts.tzinfo else reset_ts.replace(tzinfo=timezone.utc)).astimezone()
        else:
            dt = datetime.fromisoformat(str(reset_ts).replace("Z", "+00:00"))
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            dt = dt.astimezone()
        return dt.strftime("%H:%M:%S")
    except Exception:
        return str(reset_ts)


async def send_crawl_quota_report(
    job_name: str,
    status: str,
    processed_count: int,
    duration_seconds: float,
    tokens: List[Dict[str, Any]],
    details: Optional[str] = None,
    error_message: Optional[str] = None,
) -> None:
    """
    Gửi báo cáo kết quả crawl kèm hạn ngạch (quota) GitHub Token Pool lên Discord Webhook.
    """
    webhook_url = os.getenv("DISCORD_WEBHOOK_URL", "").strip()
    if not webhook_url:
        return

    hostname = os.getenv("DEPLOY_HOSTNAME", "devradar-prod")

    total_remaining = 0
    total_limit = 0
    rate_limited_count = 0
    expired_count = 0
    token_lines: List[str] = []

    for idx, t in enumerate(tokens, start=1):
        preview = t.get("token_preview") or f"token-{idx}"
        rem_raw = t.get("remaining") if t.get("remaining") is not None else t.get("rate_limit_remaining")
        lim_raw = t.get("limit") if t.get("limit") is not None else t.get("rate_limit_limit")
        rem = int(rem_raw if rem_raw is not None else 0)
        lim = int(lim_raw if lim_raw is not None else 5000)
        t_status = str(t.get("status") or "ACTIVE").upper()
        is_active = t.get("is_active", True) and t_status != "DISABLED"

        if is_active and t_status == "ACTIVE":
            total_remaining += rem
            total_limit += lim
        if t_status == "RATE_LIMITED":
            rate_limited_count += 1
        elif t_status in ("EXPIRED", "INVALID"):
            expired_count += 1

        pct = round((rem / lim) * 100, 1) if lim > 0 else 0.0
        reset_raw = t.get("reset_at") if t.get("reset_at") is not None else t.get("rate_limit_reset")
        reset_str = _format_reset_time(reset_raw)
        icon = "🟢" if (is_active and t_status == "ACTIVE" and pct > 20) else ("🟡" if t_status == "ACTIVE" else "🔴")
        token_lines.append(f"{icon} `{preview}` — **{rem}/{lim}** ({pct}%) | `{t_status}` | reset `{reset_str}`")

    overall_pct = round((total_remaining / total_limit) * 100, 1) if total_limit > 0 else 0.0

    # Giảm nhiễu Crawler monitor: chỉ gửi khi có lỗi, token hết hạn/rate-limit, không còn token hoặc quota < 30%
    has_issue = (
        status == "FAILED"
        or expired_count > 0
        or rate_limited_count > 0
        or not tokens
        or (total_limit > 0 and overall_pct < 30.0)
    )
    if not has_issue and os.getenv("CRAWL_REPORT_ALWAYS", "false").lower() != "true":
        return

    # Chọn màu Embed theo mức độ rủi ro
    if status == "FAILED" or expired_count > 0 or (total_limit > 0 and overall_pct < 10) or not tokens:
        color = 0xE74C3C  # Red
        level_badge = "🚨 KHẨN CẤP"
    elif rate_limited_count > 0 or (total_limit > 0 and overall_pct < 30):
        color = 0xE67E22  # Orange
        level_badge = "⚠️ CẢNH BÁO QUOTA"
    else:
        color = 0x2ECC71  # Green
        level_badge = "✅ HOÀN TẤT"

    fields: List[Dict[str, Any]] = [
        {"name": "Trạng thái", "value": f"`{status}`", "inline": True},
        {"name": "Số repo xử lý", "value": f"**{processed_count}**", "inline": True},
        {"name": "Thời gian", "value": f"`{duration_seconds}s`", "inline": True},
        {
            "name": "Tổng Quota Pool khả dụng",
            "value": f"**{total_remaining}/{total_limit}** ({overall_pct}%)" if total_limit > 0 else "**0/0** (Không có token khả dụng)",
            "inline": False,
        },
    ]

    if token_lines:
        token_block = "\n".join(token_lines[:10])
        if len(token_lines) > 10:
            token_block += f"\n... và {len(token_lines) - 10} token khác"
        fields.append({"name": f"Chi tiết Token Pool ({len(tokens)})", "value": token_block[:1024], "inline": False})

    if details:
        fields.append({"name": "Chi tiết phiên", "value": details[:1024], "inline": False})
    if error_message:
        fields.append({"name": "Lỗi", "value": f"```{error_message[:950]}```", "inline": False})

    embed = {
        "title": f"{level_badge} | Crawler: {job_name}",
        "color": color,
        "fields": fields,
        "footer": {"text": f"{hostname} • CrawlerGithubService"},
        "timestamp": datetime.now(timezone.utc).isoformat(),
    }

    try:
        async with httpx.AsyncClient(timeout=8.0) as client:
            await client.post(webhook_url, json={"embeds": [embed]})
    except Exception as e:
        logger.warning(f"Failed to send Discord crawl quota report: {e}")
