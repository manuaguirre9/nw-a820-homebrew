"""Files on a media player over MTP (Windows Portable Devices, through comtypes): what the installer needs for the
international NWZ-A82x, which has no drive letter. Its MTP storage is the Walkman's /contents (vfat), the same place
the Japanese model shows as a drive.

  devices()                 [(device id, friendly name, manufacturer)]
  Device(id)                open; .info() -> {model, firmware, manufacturer, name}; .storage() -> storage object id
  dev.find(path)            object id of 'HB/bin/hbplayer' under the storage, or None
  dev.read(path)            bytes of a file, or None
  dev.write(path, data)     creates the folders on the way, replaces the file
  dev.delete(path)          a file or a folder with everything in it
Windows also shows USB sticks as portable devices, so all of this can be tried on one (wpd.py --test X:)."""
import ctypes, gc, sys
from ctypes import POINTER, byref, c_ulong, c_wchar_p, pointer
import comtypes, comtypes.client
from comtypes import GUID

try:	# generated wrappers: built into the .exe by build_installer.py, generated here the first time otherwise
    from comtypes.gen import PortableDeviceApiLib as api, PortableDeviceTypesLib as types
except ImportError:
    api = comtypes.client.GetModule('portabledeviceapi.dll')
    types = comtypes.client.GetModule('portabledevicetypes.dll')

CLSCTX = comtypes.CLSCTX_INPROC_SERVER


def key(fmtid, pid, lib=None):
    k = (lib or types)._tagpropertykey()
    k.fmtid, k.pid = GUID(fmtid), pid
    return k


OBJ = '{EF6B490D-5CD8-437A-AFFC-DA8B60EE4A3C}'
K_PARENT, K_NAME, K_CTYPE, K_FORMAT, K_SIZE, K_FILENAME = (key(OBJ, p) for p in (3, 4, 7, 6, 11, 12))
DEV = '{26D4979A-E643-4626-9E2B-736DC0C92FDC}'
K_FIRMWARE, K_MAKER, K_MODEL, K_FRIENDLY = (key(DEV, p) for p in (3, 7, 8, 12))
K_CATEGORY = key('{8F052D93-ABCA-4FC5-A5AC-B01DF4DBE598}', 2)
CLIENT = '{204D9F0C-2292-4080-9F42-40664E70F859}'
K_CLIENT_NAME, K_CLIENT_MAJOR, K_CLIENT_MINOR, K_CLIENT_REV = (key(CLIENT, p) for p in (2, 3, 4, 5))
K_RESOURCE = key('{E81E79BE-34F0-41BF-B53F-F1A06AE87842}', 0, api)	# WPD_RESOURCE_DEFAULT: a file's contents
CT_FOLDER = GUID('{27E2E392-A111-48E0-AB0C-E17705A05F85}')
CT_FUNCTIONAL = GUID('{99ED0160-17FF-4C44-9D98-1D7A6F941921}')
CT_FILE = GUID('{0085E0A6-8D34-45D7-BC5C-447E59C73D48}')
FMT_FOLDER = GUID('{30010000-AE6C-4804-98BA-C57B46965FE7}')
FMT_UNSPECIFIED = GUID('{30000000-AE6C-4804-98BA-C57B46965FE7}')
CAT_STORAGE = GUID('{23F05BBC-15DE-4C2A-A55B-A9AF5CE412EF}')
STGM_READ = 0
DELETE_RECURSIVE = 1	# PORTABLE_DEVICE_DELETE_WITH_RECURSION


class WpdError(Exception):
    pass


def _init():
    try:
        comtypes.CoInitialize()	# each thread that uses WPD; a second call on the same thread is harmless
    except OSError:
        pass


def _manager():
    _init()
    return comtypes.client.CreateObject(api.PortableDeviceManager, clsctx=CLSCTX, interface=api.IPortableDeviceManager)


def _vcall(iface, slot, argtypes, *args):
    """a COM method called through the vtable, for the ones the generated wrappers declare wrongly (arrays and
    in/out values). Raises COMError like comtypes does"""
    this = ctypes.cast(iface, ctypes.c_void_p).value
    vtbl = ctypes.cast(ctypes.c_void_p.from_address(this).value, POINTER(ctypes.c_void_p))
    hr = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, *argtypes)(vtbl[slot])(this, *args)
    if hr < 0:
        raise comtypes.COMError(hr, 'WPD call failed (slot %d)' % slot, None)
    return hr


def _cotask_str(p):
    """a string the device API allocated (CoTaskMemAlloc), freed after reading"""
    s = ctypes.wstring_at(p) if p else ''
    if p:
        ctypes.windll.ole32.CoTaskMemFree(ctypes.c_void_p(p))
    return s


def _wstr(m, slot, did):
    """one of the manager's (id, buffer, length) string getters: 5 friendly name, 7 manufacturer"""
    n = c_ulong(0)
    args = (c_wchar_p, ctypes.c_void_p, POINTER(c_ulong))
    try:
        _vcall(m, slot, args, did, None, byref(n))
        if not n.value:
            return ''
        buf = ctypes.create_unicode_buffer(n.value)
        _vcall(m, slot, args, did, ctypes.cast(buf, ctypes.c_void_p), byref(n))
        return buf.value
    except comtypes.COMError:
        return ''


def devices():
    """[(id, friendly name, manufacturer)] of the portable devices Windows sees now; the id holds the USB VID/PID"""
    m = _manager()
    m.RefreshDeviceList()
    n = c_ulong(0)
    args = (ctypes.c_void_p, POINTER(c_ulong))
    _vcall(m, 3, args, None, byref(n))	# GetDevices
    if not n.value:
        return []
    ids = (ctypes.c_void_p * n.value)()
    _vcall(m, 3, args, ctypes.cast(ids, ctypes.c_void_p), byref(n))
    out = []
    for p in list(ids[:n.value]):
        did = _cotask_str(p)
        out.append((did, _wstr(m, 5, did), _wstr(m, 7, did)))
    return out


def _values():
    return comtypes.client.CreateObject(types.PortableDeviceValues, clsctx=CLSCTX, interface=types.IPortableDeviceValues)


def _keys(*ks):
    c = comtypes.client.CreateObject(types.PortableDeviceKeyCollection, clsctx=CLSCTX, interface=types.IPortableDeviceKeyCollection)
    for k in ks:
        c.Add(k)
    return c


class Device:
    def __init__(self, did):
        _init()
        self.id = did
        self.dev = comtypes.client.CreateObject(api.PortableDevice, clsctx=CLSCTX, interface=api.IPortableDevice)
        client = _values()
        client.SetStringValue(K_CLIENT_NAME, 'Walkman Homebrew Installer')
        for k, v in ((K_CLIENT_MAJOR, 1), (K_CLIENT_MINOR, 0), (K_CLIENT_REV, 0)):
            client.SetUnsignedIntegerValue(k, v)
        self.dev.Open(did, client)
        self.content = self.dev.Content()
        self.props = self.content.Properties()
        self._storage = None
        self._kids = {}	# object id -> {name: (child id, is folder)}

    def close(self):
        try:
            self.dev.Close()
        except comtypes.COMError:
            pass

    def __enter__(self):
        return self

    def __exit__(self, *a):
        self.close()

    # ---------- objects ----------
    def _get(self, oid, *ks):
        v = self.props.GetValues(oid, _keys(*ks))
        return v.QueryInterface(types.IPortableDeviceValues)	# the api library's own copy of the interface -> ours

    def _str(self, vals, k):
        try:
            return vals.GetStringValue(k)
        except comtypes.COMError:
            return ''

    def _guid(self, vals, k):
        try:
            return vals.GetGuidValue(k)
        except comtypes.COMError:
            return None

    def children(self, oid):
        """{name: (object id, is folder)} of the objects right under oid"""
        if oid in self._kids:
            return self._kids[oid]
        out = {}
        en = self.content.EnumObjects(0, oid, None)
        while True:
            p, got = ctypes.c_void_p(), c_ulong(0)
            _vcall(en, 3, (c_ulong, POINTER(ctypes.c_void_p), POINTER(c_ulong)), 1, byref(p), byref(got))	# Next
            if not got.value:
                break
            cid = _cotask_str(p.value)
            v = self._get(cid, K_NAME, K_FILENAME, K_CTYPE)
            name = self._str(v, K_FILENAME) or self._str(v, K_NAME)
            ct = self._guid(v, K_CTYPE)
            out[name] = (cid, ct in (CT_FOLDER, CT_FUNCTIONAL))
        self._kids[oid] = out
        return out

    def info(self):
        v = self._get('DEVICE', K_MODEL, K_FIRMWARE, K_MAKER, K_FRIENDLY)
        return {'model': self._str(v, K_MODEL), 'firmware': self._str(v, K_FIRMWARE),
                'manufacturer': self._str(v, K_MAKER), 'name': self._str(v, K_FRIENDLY)}

    def storage(self):
        """object id of the (first) storage: the Walkman's /contents"""
        if self._storage is None:
            for name, (cid, _) in self.children('DEVICE').items():
                if self._guid(self._get(cid, K_CATEGORY), K_CATEGORY) == CAT_STORAGE:
                    self._storage = cid
                    break
            else:
                raise WpdError('the device shows no storage')
        return self._storage

    def find(self, path):
        oid = self.storage()
        for part in [p for p in path.replace('\\', '/').split('/') if p]:
            k = self.children(oid)
            hit = next((k[n] for n in k if n.lower() == part.lower()), None)	# vfat: case does not matter
            if not hit:
                return None
            oid = hit[0]
        return oid

    # ---------- files ----------
    def read(self, path):
        oid = self.find(path)
        if not oid:
            return None
        res = self.content.Transfer()
        bufsize, stream = c_ulong(0), POINTER(types.IStream)()
        _vcall(res, 5, (c_wchar_p, ctypes.c_void_p, c_ulong, POINTER(c_ulong), ctypes.c_void_p),	# GetStream
               oid, ctypes.cast(byref(K_RESOURCE), ctypes.c_void_p), STGM_READ, byref(bufsize), ctypes.cast(byref(stream), ctypes.c_void_p))
        size = max(bufsize.value, 65536)
        buf = (ctypes.c_ubyte * size)()
        chunks = []
        while True:
            n = _stream_io(stream, 3, buf, size)	# ISequentialStream::Read
            if not n:
                break
            chunks.append(bytes(buf[:n]))
        del stream, res
        gc.collect()	# the casts above leave the stream in a reference cycle; until it is released the file can't be deleted
        return b''.join(chunks)

    def mkdirs(self, path):
        """object id of the folder path, created where missing"""
        oid = self.storage()
        for part in [p for p in path.replace('\\', '/').split('/') if p]:
            k = self.children(oid)
            hit = next((k[n] for n in k if n.lower() == part.lower()), None)
            if hit:
                oid = hit[0]
                continue
            v = _values()
            v.SetStringValue(K_PARENT, oid)
            v.SetStringValue(K_NAME, part)
            v.SetStringValue(K_FILENAME, part)
            v.SetGuidValue(K_CTYPE, CT_FOLDER)
            v.SetGuidValue(K_FORMAT, FMT_FOLDER)
            p = ctypes.c_void_p()
            _vcall(self.content, 6, (ctypes.c_void_p, POINTER(ctypes.c_void_p)), _ptr(v), byref(p))	# CreateObjectWithPropertiesOnly
            new = _cotask_str(p.value)
            self._kids.pop(oid, None)
            oid = new
        return oid

    def write(self, path, data):
        """replaces path (folders created as needed) with data"""
        parts = [p for p in path.replace('\\', '/').split('/') if p]
        parent = self.mkdirs('/'.join(parts[:-1]))
        name = parts[-1]
        old = self.children(parent)
        hit = next((old[n] for n in old if n.lower() == name.lower()), None)
        if hit:
            self._delete(hit[0], False)
            self._kids.pop(parent, None)
        v = _values()
        v.SetStringValue(K_PARENT, parent)
        v.SetStringValue(K_NAME, name)
        v.SetStringValue(K_FILENAME, name)
        v.SetUnsignedLargeIntegerValue(K_SIZE, len(data))
        v.SetGuidValue(K_CTYPE, CT_FILE)
        v.SetGuidValue(K_FORMAT, FMT_UNSPECIFIED)
        stream, bufsize = POINTER(types.IStream)(), c_ulong(0)
        _vcall(self.content, 7, (ctypes.c_void_p, ctypes.c_void_p, POINTER(c_ulong), ctypes.c_void_p),	# CreateObjectWithPropertiesAndData
               _ptr(v), ctypes.cast(byref(stream), ctypes.c_void_p), byref(bufsize), None)
        step = max(bufsize.value, 65536)
        for i in range(0, len(data), step):
            chunk = data[i:i + step]
            buf = (ctypes.c_ubyte * len(chunk)).from_buffer_copy(chunk)
            if _stream_io(stream, 4, buf, len(chunk)) != len(chunk):	# ISequentialStream::Write
                raise WpdError('short write to %s' % path)
        stream.Commit(0)
        self._kids.pop(parent, None)

    def _delete(self, oid, recursive):
        coll = comtypes.client.CreateObject(types.PortableDevicePropVariantCollection, clsctx=CLSCTX,
                                            interface=types.IPortableDevicePropVariantCollection)
        s = ctypes.create_unicode_buffer(oid)
        pv = _PROPVARIANT(31, 0, 0, 0, ctypes.cast(s, ctypes.c_void_p))	# VT_LPWSTR
        _vcall(coll, 5, (ctypes.c_void_p,), ctypes.cast(pointer(pv), ctypes.c_void_p))	# Add (copies the string)
        res = ctypes.c_void_p()
        hr = _vcall(self.content, 8, (c_ulong, ctypes.c_void_p, POINTER(ctypes.c_void_p)),	# Delete
                    DELETE_RECURSIVE if recursive else 0, _ptr(coll), byref(res))
        if hr == 1 and res.value:	# S_FALSE: the per-object result says why
            out = _PROPVARIANT()
            _vcall(res.value, 4, (c_ulong, ctypes.c_void_p), 0, ctypes.cast(pointer(out), ctypes.c_void_p))
            raise WpdError('could not delete %s (0x%08x)' % (oid, (out.p or 0) & 0xffffffff))

    def delete(self, path):
        oid = self.find(path)
        if not oid:
            return False
        parts = [p for p in path.replace('\\', '/').split('/') if p]
        self._delete(oid, True)
        self._kids.clear()
        return True


def _ptr(iface):
    return ctypes.cast(iface, ctypes.c_void_p)


class _PROPVARIANT(ctypes.Structure):
    _fields_ = [('vt', ctypes.c_ushort), ('r1', ctypes.c_ushort), ('r2', ctypes.c_ushort), ('r3', ctypes.c_ushort),
                ('p', ctypes.c_void_p), ('p2', ctypes.c_void_p)]


_IO = ctypes.WINFUNCTYPE(ctypes.HRESULT, ctypes.c_void_p, ctypes.c_void_p, c_ulong, POINTER(c_ulong))


def _stream_io(stream, slot, buf, n):
    """ISequentialStream Read (slot 3) / Write (slot 4) called through the vtable: the type library only has the
    marshalling stubs RemoteRead/RemoteWrite, declared with the buffer as an out value. Returns bytes moved"""
    this = ctypes.cast(stream, ctypes.c_void_p).value
    vtbl = ctypes.cast(ctypes.c_void_p.from_address(this).value, POINTER(ctypes.c_void_p))
    done = c_ulong(0)
    _IO(vtbl[slot])(this, ctypes.cast(buf, ctypes.c_void_p), n, byref(done))
    return done.value


def selftest(drive):
    """write, read back, replace and delete a test folder on drive (a USB stick, which Windows also shows over WPD)"""
    want = '%s\\' % drive.rstrip('\\').upper()
    did = next((d for d, name, _ in devices() if name.upper().startswith(want)), None)
    if not did:
        sys.exit('no portable device for %s: %s' % (drive, devices()))
    import os
    top = '_wpdtest_%d' % os.getpid()
    with Device(did) as dev:
        print('info', dev.info(), 'storage', dev.storage())
        blob = os.urandom(300000)
        dev.write(top + '/a/b/blob.bin', blob)
        dev.write(top + '/hello.txt', b'hello')
        assert dev.read(top + '/a/b/blob.bin') == blob, 'blob differs'
        assert dev.read(top + '/HELLO.TXT') == b'hello'	# vfat: any case
        dev.write(top + '/hello.txt', b'replaced')	# replacing a file that was just read
        assert dev.read(top + '/hello.txt') == b'replaced'
        assert dev.read(top + '/missing.txt') is None
        print('children', sorted(dev.children(dev.find(top))))
        assert dev.delete(top) and dev.find(top) is None
        dev._kids.clear()
        assert dev.find(top) is None, 'still there'
    print('WPD SELFTEST OK')


if __name__ == '__main__':
    if len(sys.argv) > 2 and sys.argv[1] == '--test':
        selftest(sys.argv[2])
    else:
        for d in devices():
            print(d)
