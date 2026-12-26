import ctypes
from ctypes import wintypes
import functools
import os
from pathlib import Path
import stat


FILE_ALL_ACCESS = 0x1F01FF
OWNER_INFORMATION = 1
DACL_INFORMATION = 4
PROTECTED_DACL_INFORMATION = 0x80000000
SE_DACL_PROTECTED = 0x1000
REPARSE_POINT = 0x400


class AclSize(ctypes.Structure):
    _fields_ = [(name, wintypes.DWORD) for name in ("count", "used", "free")]


class AllowedAce(ctypes.Structure):
    _fields_ = [("kind", wintypes.BYTE), ("flags", wintypes.BYTE),
                ("size", wintypes.WORD), ("mask", wintypes.DWORD), ("sid", wintypes.DWORD)]


class WindowsAcl:
    def __init__(self, sid):
        self.api = ctypes.WinDLL("advapi32", use_last_error=True)
        self.kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        ptr, dword = ctypes.c_void_p, wintypes.DWORD
        self.kernel.LocalFree.argtypes, self.kernel.LocalFree.restype = [ptr], ptr
        signatures = {
            "ConvertStringSidToSidW": ([wintypes.LPCWSTR, ctypes.POINTER(ptr)], wintypes.BOOL),
            "ConvertStringSecurityDescriptorToSecurityDescriptorW":
                ([wintypes.LPCWSTR, dword, ctypes.POINTER(ptr), ctypes.POINTER(dword)], wintypes.BOOL),
            "GetSecurityDescriptorDacl":
                ([ptr, ctypes.POINTER(wintypes.BOOL), ctypes.POINTER(ptr), ctypes.POINTER(wintypes.BOOL)], wintypes.BOOL),
            "GetSecurityDescriptorControl": ([ptr, ctypes.POINTER(wintypes.WORD), ctypes.POINTER(dword)], wintypes.BOOL),
            "GetNamedSecurityInfoW": ([wintypes.LPWSTR, dword, dword, ctypes.POINTER(ptr),
                                      ctypes.POINTER(ptr), ctypes.POINTER(ptr), ctypes.POINTER(ptr),
                                      ctypes.POINTER(ptr)], dword),
            "SetNamedSecurityInfoW": ([wintypes.LPWSTR, dword, dword, ptr, ptr, ptr, ptr], dword),
            "GetAclInformation": ([ptr, ptr, dword, dword], wintypes.BOOL),
            "GetAce": ([ptr, dword, ctypes.POINTER(ptr)], wintypes.BOOL),
            "EqualSid": ([ptr, ptr], wintypes.BOOL),
        }
        for name, (args, result) in signatures.items():
            fn = getattr(self.api, name)
            fn.argtypes, fn.restype = args, result
        self.sid = ptr()
        self.check(self.api.ConvertStringSidToSidW(sid, ctypes.byref(self.sid)))
        self.administrators = ptr()
        self.check(self.api.ConvertStringSidToSidW("S-1-5-32-544", ctypes.byref(self.administrators)))
        self.sddl = "D:P(A;OICI;FA;;;" + sid + ")"

    @staticmethod
    def check(ok):
        if not ok:
            raise ctypes.WinError(ctypes.get_last_error())

    def close(self):
        self.kernel.LocalFree(self.sid)
        self.kernel.LocalFree(self.administrators)

    def restricted(self, path, *, protected=False, folder=None):
        owner, acl, descriptor = ctypes.c_void_p(), ctypes.c_void_p(), ctypes.c_void_p()
        error = self.api.GetNamedSecurityInfoW(str(path), 1, OWNER_INFORMATION | DACL_INFORMATION,
                                              ctypes.byref(owner), None, ctypes.byref(acl), None,
                                              ctypes.byref(descriptor))
        if error:
            raise ctypes.WinError(error)
        try:
            if not acl or not owner or not (self.api.EqualSid(owner, self.sid)
                                           or self.api.EqualSid(owner, self.administrators)):
                return False
            control, revision = wintypes.WORD(), wintypes.DWORD()
            self.check(self.api.GetSecurityDescriptorControl(descriptor, ctypes.byref(control), ctypes.byref(revision)))
            if protected and not control.value & SE_DACL_PROTECTED:
                return False
            info = AclSize()
            self.check(self.api.GetAclInformation(acl, ctypes.byref(info), ctypes.sizeof(info), 2))
            effective = inheritable = False
            for index in range(info.count):
                pointer = ctypes.c_void_p()
                self.check(self.api.GetAce(acl, index, ctypes.byref(pointer)))
                ace = ctypes.cast(pointer, ctypes.POINTER(AllowedAce)).contents
                if ace.kind != 0 or not self.api.EqualSid(pointer.value + AllowedAce.sid.offset, self.sid):
                    return False
                if not ace.flags & 0x08 and ace.mask & FILE_ALL_ACCESS == FILE_ALL_ACCESS:
                    effective = True
                    if ace.flags & 0x07 == 0x03:
                        inheritable = True
            return effective and (inheritable or not (os.path.isdir(path) if folder is None else folder))
        finally:
            self.kernel.LocalFree(descriptor)

    def restrict(self, path):
        descriptor, acl = ctypes.c_void_p(), ctypes.c_void_p()
        present, defaulted = wintypes.BOOL(), wintypes.BOOL()
        self.check(self.api.ConvertStringSecurityDescriptorToSecurityDescriptorW(
            self.sddl, 1, ctypes.byref(descriptor), None))
        try:
            self.check(self.api.GetSecurityDescriptorDacl(descriptor, ctypes.byref(present), ctypes.byref(acl),
                                                          ctypes.byref(defaulted)))
            error = self.api.SetNamedSecurityInfoW(str(path), 1,
                OWNER_INFORMATION | DACL_INFORMATION | PROTECTED_DACL_INFORMATION, self.sid, None, acl, None)
            if error:
                raise ctypes.WinError(error)
        finally:
            self.kernel.LocalFree(descriptor)


def paths(root):
    """Every file and folder of the data directory with its lstat, the root first."""
    pending = [os.fspath(root)]
    while pending:
        path = pending.pop()
        try:
            info = os.lstat(path)
            if getattr(info, "st_file_attributes", 0) & REPARSE_POINT:
                raise OSError("Data directory contains a filesystem link; its permissions were not changed")
            if stat.S_ISDIR(info.st_mode):
                pending.extend(entry.path for entry in os.scandir(path))
        except FileNotFoundError:
            # Another workspace of a running program removes its temporary files meanwhile.
            if path == os.fspath(root):
                raise
            continue
        yield path, info


@functools.lru_cache(maxsize=1)
def link_api():
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.FindFirstFileNameW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, ctypes.POINTER(wintypes.DWORD), wintypes.LPWSTR]
    kernel.FindFirstFileNameW.restype = wintypes.HANDLE
    kernel.FindNextFileNameW.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD), wintypes.LPWSTR]
    kernel.FindNextFileNameW.restype = wintypes.BOOL
    kernel.FindClose.argtypes = [wintypes.HANDLE]
    return kernel


def link_names(path):
    """Every name of a file that has hard links, as Windows lists them, without the drive."""
    kernel, size = link_api(), 32768
    buffer, length = ctypes.create_unicode_buffer(size), wintypes.DWORD(size)
    handle = kernel.FindFirstFileNameW(os.fspath(path), 0, ctypes.byref(length), buffer)
    if handle == wintypes.HANDLE(-1).value:
        raise ctypes.WinError(ctypes.get_last_error())
    found = []
    try:
        while True:
            found.append(buffer.value)
            length = wintypes.DWORD(size)
            if not kernel.FindNextFileNameW(handle, ctypes.byref(length), buffer):
                if ctypes.get_last_error() != 38:  # ERROR_HANDLE_EOF: every name was listed
                    raise ctypes.WinError(ctypes.get_last_error())
                return found
    finally:
        kernel.FindClose(handle)


def installation(root):
    """The data directory a workspace belongs to. Its workspaces share one copy of identical saved files."""
    root = Path(root).resolve()
    return root.parent.parent if root.parent.name == "profiles" else root


def owner_acl(root, sid, *, repair=False):
    root = os.path.abspath(root)
    found, linked = [], {}
    for path, info in paths(root):
        found.append((path, stat.S_ISDIR(info.st_mode)))
        if info.st_nlink > 1 and stat.S_ISREG(info.st_mode):
            linked.setdefault((info.st_dev, info.st_ino), [info.st_nlink, []])[1].append(path)
    whole = os.path.splitdrive(installation(root))[1].rstrip("\\").casefold() + "\\"
    for expected, names in linked.values():
        if len(names) == expected:
            continue
        # Another workspace shares this file, or a link was added or removed during the scan: Windows knows every name.
        try:
            listed = link_names(names[0])
        except FileNotFoundError:
            continue
        if not all(name.casefold().startswith(whole) for name in listed):
            raise OSError("Data directory contains a hardlink outside its tree; its permissions were not changed")
    acl = WindowsAcl(sid)
    try:
        for index, (path, folder) in enumerate(found):
            try:
                if not acl.restricted(path, protected=index == 0, folder=folder):
                    if not repair:
                        return False
                    acl.restrict(path)
                    if not acl.restricted(path, protected=True, folder=folder):
                        return False
            except FileNotFoundError:
                if index == 0:
                    raise
        return True
    finally:
        acl.close()
