import base64
import hashlib
import hmac
import json
import os
import time
from typing import List, Set
import httpx
from fastapi import Depends, HTTPException, Request, status

JWT_SECRET = os.getenv("JwtSettings__Secret") or os.getenv("JWT_SECRET") or ""
IDENTITY_BASE_URL = os.getenv("IDENTITY_SERVICE_URL", "http://identity-api:8080")


def _b64url_decode(segment: str) -> bytes:
    padding = "=" * (-len(segment) % 4)
    return base64.urlsafe_b64decode(segment + padding)


def _decode_and_verify_jwt(token: str) -> dict:
    if not JWT_SECRET:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="JWT_SECRET chưa được cấu hình trên máy chủ.",
        )

    parts = token.split(".")
    if len(parts) != 3:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Token không hợp lệ.",
        )

    header_b64, payload_b64, sig_b64 = parts
    signing_input = f"{header_b64}.{payload_b64}".encode("utf-8")
    expected_sig = hmac.new(
        JWT_SECRET.encode("utf-8"), signing_input, hashlib.sha256
    ).digest()

    try:
        actual_sig = _b64url_decode(sig_b64)
    except Exception:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Chữ ký token không hợp lệ.",
        )

    if not hmac.compare_digest(expected_sig, actual_sig):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Xác thực chữ ký JWT thất bại.",
        )

    try:
        payload = json.loads(_b64url_decode(payload_b64).decode("utf-8"))
    except Exception:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Không thể giải mã payload JWT.",
        )

    exp = payload.get("exp")
    if exp is not None and time.time() > float(exp):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Phiên đăng nhập đã hết hạn.",
        )

    return payload


async def _fetch_live_permissions(user_id: str, token: str, payload: dict) -> Set[str]:
    try:
        async with httpx.AsyncClient(timeout=2.5) as client:
            resp = await client.get(
                f"{IDENTITY_BASE_URL}/api/v1/Menus/permissions/for-user/{user_id}",
                headers={"Authorization": f"Bearer {token}"},
            )
            if resp.status_code == 200:
                body = resp.json()
                items = body.get("data") if isinstance(body, dict) else body
                if isinstance(items, list):
                    return {
                        str(item.get("code", "")).upper()
                        for item in items
                        if isinstance(item, dict) and item.get("code")
                    }
    except Exception:
        pass

    # Fallback về claims trong JWT nếu IdentityService tạm thời không phản hồi
    raw_perms = payload.get("permission", [])
    if isinstance(raw_perms, str):
        return {raw_perms.upper()}
    if isinstance(raw_perms, list):
        return {str(p).upper() for p in raw_perms}
    return set()


def require_permission(perm_code: str):
    async def _dependency(request: Request) -> dict:
        auth_header = request.headers.get("Authorization", "")
        if not auth_header.lower().startswith("bearer "):
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Thiếu Bearer Token xác thực.",
            )

        token = auth_header[7:].strip()
        payload = _decode_and_verify_jwt(token)
        user_id = str(payload.get("user_id") or payload.get("sub") or "")
        if not user_id:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Token không chứa thông tin định danh người dùng.",
            )

        live_perms = await _fetch_live_permissions(user_id, token, payload)
        if perm_code.upper() not in live_perms:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=f"Bạn không có quyền [{perm_code}] để thực hiện thao tác này.",
            )
        return payload

    return Depends(_dependency)


def _extract_bearer_payload(request: Request) -> dict:
    auth_header = request.headers.get("Authorization", "")
    if not auth_header.lower().startswith("bearer "):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Thiếu Bearer Token xác thực.",
        )

    token = auth_header[7:].strip()
    payload = _decode_and_verify_jwt(token)
    user_id = str(payload.get("user_id") or payload.get("sub") or "")
    if not user_id:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Token không chứa thông tin định danh người dùng.",
        )
    return payload


def _extract_roles(payload: dict) -> Set[str]:
    raw = (
        payload.get("roles")
        or payload.get("role")
        or payload.get("http://schemas.microsoft.com/ws/2008/06/identity/claims/role")
        or []
    )
    if isinstance(raw, str):
        return {raw.lower()}
    if isinstance(raw, list):
        return {str(r).lower() for r in raw}
    return set()


async def get_current_user(request: Request) -> dict:
    return _extract_bearer_payload(request)


def require_admin():
    async def _dependency(request: Request) -> dict:
        payload = _extract_bearer_payload(request)
        roles = _extract_roles(payload)
        if "admin" not in roles:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Chỉ Admin mới có quyền thực hiện thao tác này.",
            )
        return payload

    return Depends(_dependency)
