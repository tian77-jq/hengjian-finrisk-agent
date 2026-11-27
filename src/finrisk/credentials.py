"""Backend credential access: explicit env or three approved Windows targets.

Never enumerate credentials, serialize their blobs, or return values to a view.
The Windows source is opt-in; absence never falls back to another source.
"""
from __future__ import annotations

import ctypes
import os
from ctypes import wintypes

from .errors import InvalidInput

TARGETS = {
    "deepseek/direct": "FinancialAgent/DeepSeek",
    "deepseek/tokenhub": "FinancialAgent/TokenHub",
    "hy4/tokenhub": "FinancialAgent/TokenHub",
    "typesafe/jev": "FinancialAgent/Jev",
}


class CredentialUnavailable(InvalidInput):
    pass


class _Credential(ctypes.Structure):
    _fields_ = [("Flags", wintypes.DWORD), ("Type", wintypes.DWORD),
                ("TargetName", wintypes.LPWSTR), ("Comment", wintypes.LPWSTR),
                ("LastWritten", wintypes.FILETIME), ("CredentialBlobSize", wintypes.DWORD),
                ("CredentialBlob", ctypes.c_void_p), ("Persist", wintypes.DWORD),
                ("AttributeCount", wintypes.DWORD), ("Attributes", ctypes.c_void_p),
                ("TargetAlias", wintypes.LPWSTR), ("UserName", wintypes.LPWSTR)]


def _windows_api():
    if os.name != "nt":
        raise CredentialUnavailable("windows_credentials_unsupported_platform")
    api = ctypes.WinDLL("Advapi32.dll", use_last_error=True)
    api.CredReadW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD,
                              ctypes.POINTER(ctypes.c_void_p)]
    api.CredReadW.restype = wintypes.BOOL
    api.CredFree.argtypes = [ctypes.c_void_p]
    api.CredFree.restype = None
    return api


def _read_windows(target: str, *, reveal: bool):
    if target not in TARGETS.values():
        raise CredentialUnavailable("credential_target_not_allowed")
    api = _windows_api()
    pointer = ctypes.c_void_p()
    if not api.CredReadW(target, 1, 0, ctypes.byref(pointer)):
        error = ctypes.get_last_error()
        if error == 1168:
            return None if reveal else False
        raise CredentialUnavailable("credential_store_unavailable:" + str(error))
    blob, size = None, 0
    try:
        item = ctypes.cast(pointer, ctypes.POINTER(_Credential)).contents
        blob, size = item.CredentialBlob, int(item.CredentialBlobSize)
        if item.Type != 1 or not blob or size == 0 or size > 2560 or size % 2:
            raise CredentialUnavailable("credential_blob_invalid")
        if not reveal:
            return True  # no Python secret string is materialized for a status check
        value = ctypes.wstring_at(blob, size // 2).rstrip("\x00")
        if not value:
            raise CredentialUnavailable("credential_empty")
        return value
    finally:
        if blob and 0 < size <= 2560:
            ctypes.memset(blob, 0, size)
        api.CredFree(pointer)


def target_for(config) -> str:
    target = TARGETS.get(config.provider.strip().lower())
    if not target:
        raise CredentialUnavailable("credential_provider_not_allowed")
    return target


def credential_available(config) -> bool:
    if config.credential_source == "env":
        return bool(config.credential_env and os.environ.get(config.credential_env))
    if config.credential_source != "windows":
        return False
    try:
        return bool(_read_windows(target_for(config), reveal=False))
    except CredentialUnavailable:
        return False


def read_credential(config) -> str:
    if config.credential_source == "env":
        return os.environ.get(config.credential_env, "")
    if config.credential_source == "windows":
        return _read_windows(target_for(config), reveal=True) or ""
    raise CredentialUnavailable("credential_source_invalid")
