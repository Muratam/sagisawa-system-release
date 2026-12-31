"""標準ライブラリにない機能だけ、ctypes で Windows の API を呼ぶ。"""
import sys

assert sys.platform == "win32"  # 型の検査を、Windows のときだけにする。

import ctypes
from ctypes import POINTER, c_size_t, c_uint64, c_void_p
from ctypes.wintypes import BOOL, DWORD, FILETIME, HANDLE, LPCWSTR, LPWSTR, UINT
from typing import Any

kernel = ctypes.WinDLL("kernel32", use_last_error=True)
_security = ctypes.WinDLL("advapi32", use_last_error=True)
_native = ctypes.WinDLL("ntdll")


def _bind(library: ctypes.WinDLL, name: str, result: Any, *arguments: Any) -> Any:
    """偽を返したら OSError にする関数。"""
    def check(found: Any, *_: object) -> Any:
        if not found:
            raise ctypes.WinError(ctypes.get_last_error())
        return found

    function = library[name]
    function.restype, function.argtypes, function.errcheck = result, arguments, check
    return function


CloseHandle = _bind(kernel, "CloseHandle", BOOL, HANDLE)
OpenProcess = _bind(kernel, "OpenProcess", HANDLE, DWORD, BOOL, DWORD)
TerminateProcess = _bind(kernel, "TerminateProcess", BOOL, HANDLE, UINT)
GetProcessTimes = _bind(kernel, "GetProcessTimes", BOOL, HANDLE, *[POINTER(FILETIME)] * 4)
CreateJobObject = _bind(kernel, "CreateJobObjectW", HANDLE, c_void_p, LPCWSTR)
SetInformationJobObject = _bind(kernel, "SetInformationJobObject", BOOL, HANDLE, ctypes.c_int, c_void_p, DWORD)
QueryInformationJobObject = _bind(
    kernel, "QueryInformationJobObject", BOOL, HANDLE, ctypes.c_int, c_void_p, DWORD, c_void_p)
AssignProcessToJobObject = _bind(kernel, "AssignProcessToJobObject", BOOL, HANDLE, HANDLE)
TerminateJobObject = _bind(kernel, "TerminateJobObject", BOOL, HANDLE, UINT)
IsProcessInJob = _bind(kernel, "IsProcessInJob", BOOL, HANDLE, HANDLE, POINTER(BOOL))
WaitForSingleObject = kernel.WaitForSingleObject
WaitForSingleObject.argtypes = [HANDLE, DWORD]
ReadProcessMemory = _bind(kernel, "ReadProcessMemory", BOOL, HANDLE, c_void_p, c_void_p, c_size_t, c_void_p)
PeekNamedPipe = _bind(kernel, "PeekNamedPipe", BOOL, HANDLE, c_void_p, DWORD, c_void_p, POINTER(DWORD), c_void_p)
CreateFile = _bind(kernel, "CreateFileW", c_void_p, LPCWSTR, DWORD, DWORD, c_void_p, DWORD, DWORD, HANDLE)
CancelIoEx = _bind(kernel, "CancelIoEx", BOOL, HANDLE, c_void_p)
GetFinalPath = _bind(kernel, "GetFinalPathNameByHandleW", DWORD, HANDLE, LPWSTR, DWORD, DWORD)
GlobalMemoryStatusEx = _bind(kernel, "GlobalMemoryStatusEx", BOOL, c_void_p)
GetSystemTimes = _bind(kernel, "GetSystemTimes", BOOL, *[POINTER(FILETIME)] * 3)
GetSystemWindowsDirectory = _bind(kernel, "GetSystemWindowsDirectoryW", UINT, LPWSTR, UINT)
GetDiskFreeSpaceEx = _bind(kernel, "GetDiskFreeSpaceExW", BOOL, LPCWSTR, *[POINTER(c_uint64)] * 3)
LocalFree = kernel.LocalFree
LocalFree.argtypes, LocalFree.restype = [c_void_p], c_void_p
NtResumeProcess = _native.NtResumeProcess  # subprocess は止めて作ったスレッドのハンドルを残さないため、プロセスごと動かす。
NtResumeProcess.argtypes = [HANDLE]
NtQuerySystemInformation = _native.NtQuerySystemInformation
NtQuerySystemInformation.argtypes = [ctypes.c_int, c_void_p, DWORD, POINTER(DWORD)]
NtQueryInformationProcess = _native.NtQueryInformationProcess
NtQueryInformationProcess.argtypes = [HANDLE, ctypes.c_int, c_void_p, DWORD, c_void_p]
OpenProcessToken = _bind(_security, "OpenProcessToken", BOOL, HANDLE, DWORD, POINTER(HANDLE))
GetTokenInformation = _bind(_security, "GetTokenInformation", BOOL, HANDLE, ctypes.c_int, c_void_p, DWORD, POINTER(DWORD))
ConvertSidToStringSid = _bind(_security, "ConvertSidToStringSidW", BOOL, c_void_p, POINTER(c_void_p))
ConvertStringSecurity = _bind(
    _security, "ConvertStringSecurityDescriptorToSecurityDescriptorW", BOOL, LPCWSTR, DWORD, POINTER(c_void_p), c_void_p)
GetAce = _bind(_security, "GetAce", BOOL, c_void_p, DWORD, POINTER(c_void_p))
GetNamedSecurityInfo = _security.GetNamedSecurityInfoW
GetNamedSecurityInfo.argtypes = [LPCWSTR, ctypes.c_int, DWORD, *[POINTER(c_void_p)] * 5]


def number(time: FILETIME) -> int:
    return int(time.dwHighDateTime << 32 | time.dwLowDateTime)
