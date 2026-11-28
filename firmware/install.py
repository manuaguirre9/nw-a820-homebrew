"""One-step installer for the NW-A82x (Japanese 1.02 firmware) homebrew. Windows, Python 3 + cryptography.
International NWZ-A82x units (MTP only, no drive letter): python install.py --intl [--check | --uninstall | --reflash],
see "international models" below.
The same steps run behind the installer window (installer_gui.py, built into Walkman-Homebrew-Installer.exe).

  python install.py --check       finds the Walkman, downloads and checks Sony's updater, builds the hook firmware;
                                  writes nothing to the Walkman
  python install.py               the above, then copies the homebrew (build/HB from build_all.sh) and flashes the
                                  hook firmware if the Walkman does not have it yet (1.02-41)
  python install.py --reflash     the same, flashing 1.02-41 again even if it is there (to test the flashing)
  python install.py --firmware    a Walkman with an older firmware (1.00, 1.01): flashes Sony's official 1.02 first
  python install.py --uninstall   flashes Sony's official firmware back and removes H:\\HB\\boot.sh (the homebrew
                                  files stay until you delete H:\\HB)
Options: --drive H:   --hb path\\to\\build\\HB   --cache folder (default: %USERPROFILE%\\.walkman-hb)

Every file is checked against a known MD5: Sony's updater, the official firmware inside it, and the hook firmware
built from it (the same bytes as the developer's tested unit). Nothing from Sony is shipped with this project."""
import argparse, ctypes, gzip, hashlib, io, os, shutil, struct, subprocess, sys, tarfile, time, urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
FROZEN = getattr(sys, 'frozen', False)	# inside the PyInstaller .exe: the homebrew is bundled next to the code
BUNDLE = getattr(sys, '_MEIPASS', HERE)
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(HERE, '..', 'homebrew', 'bt'))
import build_hb, fwtrig, patch_a2d
from upgpack import unpack

UPDATER_URL = 'http://walkman.update.sony.net/fw/pc/A820/NW-A820_V1_02.exe'
UPDATER_MD5 = '7ed36a5255b90f8ced476713a5cde81b'
OFFICIAL_MD5 = 'fa3c6ae0152eb26c9ce94570735f0318'	# NW_WM_FW.UPG inside it: JP 1.02
HOOK_MD5 = 'ee63d042897953614389f6224051275a'	# build_hb.build_hook(official): 1.02-41
A2D_MD5 = '106ac24f1f4295a152788165fcb30fc4'	# patch_a2d.py on the official a2d_demo_app (the tested unit's)
CACERT_URL = 'https://curl.se/ca/cacert.pem'
VERSION = '0.4.0'	# this release of the homebrew; written to H:\HB\version.txt when it is copied
MODELS = ('NW-A826', 'NW-A828', 'NW-A829')
HOOK_SUBREV = '41'

# international NWZ-A82x: Sony's own updater (patched so it finds the Walkman on Windows 10/11) flashes it, the
# files go over MTP. The hook is checked by its uncompressed root filesystem: the same as on the NWZ-A829 that runs
# the homebrew (GustavoAco, issue #2); only the gzip around it can differ between Python versions.
INTL_UPDATER_URL = 'http://walkman.update.sony.net/fw/pc/ZA820/NWZ-A820_V1_02.exe'
INTL_UPDATER_MD5 = '251a466c90e5d7c6ab2a2215d0c8b99b'
INTL_OFFICIAL_MD5 = 'fbc2ca819b5131aa7bb4245cafc740ce'	# NW_WM_FW.UPG inside it: intl 1.02
INTL_HOOK_ROOTFS_MD5 = '50da94cac92cb7cc4e3db64180ad7083'	# build_hb.build_hook(official, 'intl'): its rootfs tar
INTL_DLL = 'FWUpdaterCom.dll'
INTL_DLL_MD5, INTL_DLL_PATCHED_MD5 = '47344d9d137ee1c11edbbb20e6acaf88', '00fb3d6bd41b116114441fec2fd68e0a'
INTL_DLL_PATCH = (0x2FA08, b'WUDFRd\0\0', b'WUDFWpd\0')	# the driver it looks for: Windows 10/11 use WUDFWpdMtp
INTL_MODELS = ('NWZ-A826', 'NWZ-A828', 'NWZ-A829')
INTL_USB = 'vid_054c&pid_035b'
DEFAULT_HB = os.path.join(BUNDLE, 'HB') if FROZEN else os.path.join(HERE, '..', 'build', 'HB')
DEFAULT_CACHE = os.path.join(os.path.expanduser('~'), '.walkman-hb')
NO_WINDOW = getattr(subprocess, 'CREATE_NO_WINDOW', 0)


class InstallError(Exception):
    """a step failed; the message is for the user (es: the same in Spanish, for the installer window)"""
    def __init__(self, en, es=None):
        super().__init__(en)
        self.es = es or en


LOG = print	# the installer window replaces it


def say(*a):
    LOG(' '.join(str(x) for x in a))


def md5(b): return hashlib.md5(b).hexdigest()


# ---------- finding the Walkman ----------

def drives():
    """drive letters that could be the Walkman (removable or fixed, not A:-C:)"""
    out = []
    mask = ctypes.windll.kernel32.GetLogicalDrives()
    for i in range(3, 26):
        if mask & (1 << i):
            d = '%s:' % chr(65 + i)
            if ctypes.windll.kernel32.GetDriveTypeW(d + '\\') in (2, 3):	# DRIVE_REMOVABLE, DRIVE_FIXED
                out.append(d)
    return out


def scan():
    """(drive, info) of the first Walkman that answers Sony's DEVINFO; (drive, None) for a Walkman that only answers
    INQUIRY (the homebrew player's USB mode); (None, None) if there is none"""
    quiet = None
    for d in drives():
        info = fwtrig.devinfo(d)
        if info:
            return d, info
        if quiet is None and fwtrig.is_walkman(d):
            quiet = d
    return quiet, None


def find_walkman(drive):
    if drive:
        info = fwtrig.devinfo(drive)
        if info:
            return drive, info
    else:
        d, info = scan()
        if info:
            return d, info
    raise InstallError('no Walkman found%s. Connect it with USB (Sony UI, not the homebrew player) and try again.'
                       % (' on ' + drive if drive else ''),
                       'No encontré el Walkman. Conectalo por USB (en el modo de Sony, no en el reproductor homebrew) y probá de nuevo.')


def check_model(info):
    if info['product'] not in MODELS:
        raise InstallError('%s is not a Japanese NW-A82x. International NWZ-A82x units are not supported yet.' % info['product'],
                           '%s no es un NW-A82x japonés. Los modelos internacionales NWZ-A82x todavía no están soportados.' % info['product'])


# ---------- Sony's firmware and what is built from it ----------

def sony_updater(cache, url, want_md5, out, files='NW_WM_FW.UPG', progress=None):
    """Sony's updater from url, downloaded once into cache and checked; the files of its cabinet that match files
    (an expand.exe pattern) extracted into cache/out, which is returned. progress(done, total)"""
    os.makedirs(cache, exist_ok=True)
    exe = os.path.join(cache, url.rsplit('/', 1)[1])
    if not os.path.exists(exe) or md5(open(exe, 'rb').read()) != want_md5:
        say('downloading Sony\'s updater (12 MB) from %s' % url)
        hook = (lambda n, bs, total: progress(min(n * bs, total), total)) if progress else None
        try:
            urllib.request.urlretrieve(url, exe + '.part', hook)
        except OSError as e:
            raise InstallError('could not download Sony\'s firmware (%s). Check the internet connection and try again.' % e,
                               'No se pudo descargar el firmware de Sony (%s). Revisá la conexión a internet y probá de nuevo.' % e)
        os.replace(exe + '.part', exe)
    d = open(exe, 'rb').read()
    if md5(d) != want_md5:
        os.remove(exe)
        raise InstallError('Sony\'s updater did not download correctly (MD5 %s). Try again.' % md5(d),
                           'El firmware de Sony no se descargó bien (MD5 %s). Probá de nuevo.' % md5(d))
    i = d.find(b'MSCF\0\0\0\0')
    if i < 0:
        raise InstallError('no cabinet inside Sony\'s updater', 'El archivo de Sony no tiene el formato esperado.')
    n = struct.unpack_from('<I', d, i + 8)[0]
    cab = os.path.join(cache, out + '.cab')
    open(cab, 'wb').write(d[i:i + n])
    dst = os.path.join(cache, out)
    os.makedirs(dst, exist_ok=True)
    r = subprocess.run([os.path.join(os.environ.get('SystemRoot', r'C:\Windows'), 'System32', 'expand.exe'), cab, '-F:' + files, dst],
                       capture_output=True, creationflags=NO_WINDOW)
    if r.returncode or not os.path.exists(os.path.join(dst, 'NW_WM_FW.UPG')):
        raise InstallError('could not extract the firmware from Sony\'s updater (expand.exe)',
                           'No se pudo extraer el firmware del archivo de Sony (expand.exe).')
    return dst


def official_firmware(cache, progress=None):
    """Sony's JP 1.02 NW_WM_FW.UPG (bytes), from the updater downloaded once into cache. progress(done, total)"""
    d = sony_updater(cache, UPDATER_URL, UPDATER_MD5, 'cab', progress=progress)
    b = open(os.path.join(d, 'NW_WM_FW.UPG'), 'rb').read()
    if md5(b) != OFFICIAL_MD5:
        raise InstallError('the official firmware does not have the expected MD5 (%s)' % md5(b),
                           'El firmware oficial no es el esperado (MD5 %s). No se instaló nada.' % md5(b))
    say('official firmware 1.02: OK (%s)' % OFFICIAL_MD5)
    return b


def hook_firmware(official):
    hook = build_hb.build_hook(official)
    if md5(hook) != HOOK_MD5:
        raise InstallError('the hook firmware came out different (%s): not flashing it' % md5(hook),
                           'El firmware modificado no salió idéntico al probado (%s). No se instaló nada.' % md5(hook))
    say('hook firmware 1.02-%s: OK (%s)' % (HOOK_SUBREV, HOOK_MD5))
    return hook


def rootfs_file(official, name, key=build_hb.JPKEY):
    """one file of the official firmware's root filesystem"""
    sig, files = unpack(official, key)
    t = tarfile.open(fileobj=io.BytesIO(gzip.decompress(files[3])))
    return t.extractfile(name).read()


def a2d_hb(official, key=build_hb.JPKEY):
    """Sony/CSR's Bluetooth tool, patched to start with the remembered device (homebrew/bt/patch_a2d.py); the
    international firmware has the same binary"""
    try:
        b = patch_a2d.patch(rootfs_file(official, './usr/local/test/bt/a2d_demo_app', key))
    except ValueError as e:
        raise InstallError('patching the Bluetooth helper: %s' % e, 'Falló la preparación del ayudante de Bluetooth: %s' % e)
    if md5(b) != A2D_MD5:
        raise InstallError('the patched Bluetooth helper came out different (%s)' % md5(b),
                           'El ayudante de Bluetooth no salió idéntico al probado (%s). No se instaló nada.' % md5(b))
    say('Bluetooth helper a2d_hb: OK (%s)' % A2D_MD5)
    return b


# ---------- writing to the Walkman ----------

def wait_for(rev, subrev, minutes=8, tick=None):
    """after a flash: the Walkman disconnects, updates and comes back (maybe as another drive letter); its drive once
    it reports rev-subrev, else None. tick(seconds, gone) is called every few seconds"""
    say('waiting for the Walkman to update and come back')
    gone, t0 = False, time.time()
    while time.time() - t0 < minutes * 60:
        time.sleep(3)
        d, info = scan()
        if tick:
            tick(time.time() - t0, gone)
        if not info:
            gone = True
            continue
        if gone and info['rev'] == rev and info['subrev'] == subrev:
            say('back as %s: %s %s-%s' % (d, info['product'], info['rev'], info['subrev']))
            return d
    return None


def flash(drive, upg, want_md5, rev, subrev, tick=None):
    """copies upg to the Walkman, makes it flash it and waits until it is back; returns its drive"""
    p = os.path.join(drive + '\\', 'NW_WM_FW.UPG')
    if shutil.disk_usage(drive + '\\').free < len(upg) + (4 << 20):
        raise InstallError('the Walkman needs %d MB free for the update. Delete something from it and try again.' % ((len(upg) >> 20) + 5),
                           'El Walkman necesita %d MB libres para la actualización. Borrá algo y probá de nuevo.' % ((len(upg) >> 20) + 5))
    open(p, 'wb').write(upg)
    if md5(open(p, 'rb').read()) != want_md5:
        raise InstallError('the copy of the firmware on the Walkman is not intact. Try again.',
                           'La copia del firmware en el Walkman no quedó bien. Probá de nuevo.')
    if not fwtrig.trigger(drive, want_md5):
        raise InstallError('the Walkman did not accept the update command. Unplug it, plug it in again and retry.',
                           'El Walkman no aceptó la orden de actualizar. Desconectalo, volvé a conectarlo y probá de nuevo.')
    back = wait_for(rev, subrev, tick=tick)
    if not back:
        raise InstallError('the Walkman did not come back with firmware %s-%s in time. If its screen still shows the'
                           ' update, wait for it to finish; then unplug it, plug it in again and run the installer once more.' % (rev, subrev),
                           'El Walkman no volvió con el firmware %s-%s a tiempo. Si su pantalla sigue actualizando, esperá a que termine;'
                           ' después desconectalo, volvé a conectarlo y abrí el instalador otra vez.' % (rev, subrev))
    try:
        os.remove(os.path.join(back + '\\', 'NW_WM_FW.UPG'))
    except OSError:
        pass
    return back


def copy_homebrew(drive, hb, a2d):
    """H:\\HB from the build, the Bluetooth helper, certificates for HTTPS and the content folders; files copied"""
    if not os.path.isdir(hb) or not os.path.exists(os.path.join(hb, 'bin', 'hbplayer')):
        raise InstallError('no homebrew build at %s: run "sh build_all.sh" first (or use --hb)' % hb,
                           'Faltan los archivos del homebrew en %s.' % hb)
    dst = os.path.join(drive + '\\', 'HB')
    n = 0
    for root, dirs, files in os.walk(hb):
        rel = os.path.relpath(root, hb)
        os.makedirs(os.path.join(dst, rel), exist_ok=True)
        for f in files:
            shutil.copyfile(os.path.join(root, f), os.path.join(dst, rel, f)); n += 1
    open(os.path.join(dst, 'bin', 'a2d_hb'), 'wb').write(a2d)
    if not os.path.exists(os.path.join(dst, 'cacert.pem')):
        try:
            urllib.request.urlretrieve(CACERT_URL, os.path.join(dst, 'cacert.pem'))
            say('certificates for HTTPS: cacert.pem')
        except OSError as e:
            say('(no cacert.pem: %s; podcasts will use HTTPS without checking certificates)' % e)
    for f in ('Music', 'Audiolibros', 'Podcasts', 'Juegos'):
        os.makedirs(os.path.join(drive + '\\', f), exist_ok=True)
    open(os.path.join(dst, 'version.txt'), 'w').write(VERSION + '\n')	# so the installer can tell when there is something newer
    fwtrig.flush(drive)
    say('%d files copied to %s' % (n + 1, dst))
    return n + 1


def installed_version(drive):
    """the homebrew release on the Walkman (H:\\HB\\version.txt), or None (none, or older than 0.2.1, which had no file)"""
    try:
        v = open(os.path.join(drive + '\\', 'HB', 'version.txt'), encoding='utf-8').read().strip()
        return v if v and len(v) < 32 else None
    except OSError:
        return None


def version_key(v):
    """'0.2.1' -> (0, 2, 1) for comparing; anything unreadable sorts as the oldest"""
    try:
        return tuple(int(x) for x in v.split('.'))
    except (AttributeError, ValueError):
        return ()


def disable_homebrew(drive):
    boot = os.path.join(drive + '\\', 'HB', 'boot.sh')
    if os.path.exists(boot):
        os.replace(boot, boot + '.off')


# ---------- international models (NWZ-A82x): MTP and Sony's updater ----------

def intl_updater(cache, progress=None):
    """Sony's international updater, unpacked into cache/intl, with its DLL patched to find the Walkman on Windows
    10/11 (Sony's copy looks for the driver WUDFRd; current Windows use WUDFWpdMtp). The patch is applied here, to
    the copy downloaded from Sony: no Sony file is shipped. Returns (folder, official firmware bytes)"""
    d = sony_updater(cache, INTL_UPDATER_URL, INTL_UPDATER_MD5, 'intl', '*', progress)	# fresh files every time
    official = open(os.path.join(d, 'NW_WM_FW.UPG'), 'rb').read()
    if md5(official) != INTL_OFFICIAL_MD5:
        raise InstallError('the official international firmware does not have the expected MD5 (%s)' % md5(official),
                           'El firmware oficial internacional no es el esperado (MD5 %s). No se instaló nada.' % md5(official))
    dll = os.path.join(d, INTL_DLL)
    b = bytearray(open(dll, 'rb').read())
    off, old, new = INTL_DLL_PATCH
    if md5(b) != INTL_DLL_MD5 or b[off:off + len(old)] != old:
        raise InstallError('Sony\'s updater is not the expected one (%s)' % md5(b), 'El actualizador de Sony no es el esperado.')
    b[off:off + len(new)] = new
    if md5(b) != INTL_DLL_PATCHED_MD5:
        raise InstallError('could not prepare Sony\'s updater (%s)' % md5(b), 'No se pudo preparar el actualizador de Sony.')
    open(dll, 'wb').write(b)
    say('official international firmware 1.02: OK (%s); Sony\'s updater ready for Windows 10/11' % INTL_OFFICIAL_MD5)
    return d, official


def intl_hook_firmware(official):
    """the hook firmware for the NWZ-A82x, checked by its root filesystem (the tested unit's) and its other files
    (Sony's, unchanged)"""
    hook = build_hb.build_hook(official, 'intl')
    sig, files = unpack(hook, build_hb.INTLKEY)
    osig, ofiles = unpack(official, build_hb.INTLKEY)
    tar = gzip.decompress(files[3])
    if sig != osig or files[:3] != ofiles[:3] or md5(tar) != INTL_HOOK_ROOTFS_MD5:
        raise InstallError('the hook firmware came out different (%s): not flashing it' % md5(tar),
                           'El firmware modificado no salió idéntico al probado (%s). No se instaló nada.' % md5(tar))
    say('international hook firmware 1.02-%s: OK (rootfs %s, file %s)' % (HOOK_SUBREV, INTL_HOOK_ROOTFS_MD5, md5(hook)))
    return hook


def find_intl():
    """(device id, info) of the first NWZ-A82x Windows sees over MTP; (id, None) if it does not answer (busy);
    (None, None) if there is none. info: model, firmware, name, manufacturer, hbver (HB\version.txt), boot
    (HB\boot.sh is there), booted (HB\boot_log.txt is there: the hook firmware ran it)"""
    import wpd
    for did, name, maker in wpd.devices():
        if INTL_USB not in did.lower():
            continue
        try:
            with wpd.Device(did) as dev:
                info = dev.info()
                v = dev.read('HB/version.txt')
                info['hbver'] = v.decode('utf-8', 'replace').strip() if v and len(v) < 32 else None
                info['boot'] = bool(dev.find('HB/boot.sh'))
                info['booted'] = bool(dev.find('HB/boot_log.txt'))
            return did, info
        except Exception as e:	# busy (Sony's updater, Explorer copying) or not answering yet
            say('MTP: %s: %r' % (name, e))
            return did, None
    return None, None


def check_intl_model(info):
    if not any(m in (info.get('model') or '') for m in INTL_MODELS):
        raise InstallError('%s is not an NWZ-A82x' % info.get('model'), '%s no es un NWZ-A82x.' % info.get('model'))


def copy_homebrew_mtp(did, hb, a2d, progress=None):
    """copy_homebrew over MTP: the files of hb to HB on the Walkman, the Bluetooth helper, certificates, the content
    folders and version.txt; the player is read back to check it. progress(done, total)"""
    import wpd
    if not os.path.isdir(hb) or not os.path.exists(os.path.join(hb, 'bin', 'hbplayer')):
        raise InstallError('no homebrew build at %s: run "sh build_all.sh" first (or use --hb)' % hb,
                           'Faltan los archivos del homebrew en %s.' % hb)
    todo = [(os.path.join(r, f), os.path.relpath(os.path.join(r, f), hb).replace(os.sep, '/'))
            for r, _, fs in os.walk(hb) for f in fs]
    try:
        with wpd.Device(did) as dev:
            for i, (src, rel) in enumerate(todo):
                dev.write('HB/' + rel, open(src, 'rb').read())
                if progress:
                    progress(i + 1, len(todo) + 1)
            dev.write('HB/bin/a2d_hb', a2d)
            if not dev.find('HB/cacert.pem'):
                try:
                    dev.write('HB/cacert.pem', urllib.request.urlopen(CACERT_URL, timeout=30).read())
                    say('certificates for HTTPS: cacert.pem')
                except OSError as e:
                    say('(no cacert.pem: %s; podcasts will use HTTPS without checking certificates)' % e)
            for f in ('Music', 'Audiolibros', 'Podcasts', 'Juegos'):
                dev.mkdirs(f)
            dev.write('HB/version.txt', (VERSION + '\n').encode())
            if dev.read('HB/bin/hbplayer') != open(os.path.join(hb, 'bin', 'hbplayer'), 'rb').read():
                raise InstallError('the copy of the player on the Walkman is not intact. Try again.',
                                   'La copia del reproductor en el Walkman no quedó bien. Probá de nuevo.')
    except InstallError:
        raise
    except Exception as e:
        raise InstallError('copying to the Walkman over MTP failed (%s). Unplug it, plug it in again, close other programs'
                           ' that use it and retry.' % e,
                           'Falló la copia al Walkman (%s). Desconectalo, volvé a conectarlo, cerrá otros programas que lo'
                           ' estén usando y probá de nuevo.' % e)
    say('%d files copied to HB over MTP' % (len(todo) + 2))
    return len(todo) + 2


def disable_homebrew_mtp(did):
    """HB\boot.sh -> HB\boot.sh.off over MTP: the next boot is stock even with the hook firmware"""
    import wpd
    with wpd.Device(did) as dev:
        b = dev.read('HB/boot.sh')
        if b is not None:
            dev.write('HB/boot.sh.off', b)
            dev.delete('HB/boot.sh')


def run_sony_updater(folder, upg, tick=None):
    """puts upg in the updater's folder and runs Sony's updater, which the user follows (it has no silent mode); it
    copies the firmware, the Walkman flashes it and restarts. Returns when its window is closed"""
    p = os.path.join(folder, 'NW_WM_FW.UPG')
    open(p, 'wb').write(upg)
    if md5(open(p, 'rb').read()) != md5(upg):
        raise InstallError('could not write the firmware for Sony\'s updater', 'No se pudo preparar el firmware.')
    say('starting Sony\'s updater with %s' % md5(upg))
    t0 = time.time()
    h = shell_run(os.path.join(folder, 'FWUpdater.exe'), folder)
    k32 = ctypes.windll.kernel32
    try:
        h = ctypes.c_void_p(h)
        while k32.WaitForSingleObject(h, 1000) == 0x102:	# WAIT_TIMEOUT
            if tick:
                tick(time.time() - t0)
        code = ctypes.c_ulong(0)
        k32.GetExitCodeProcess(h, ctypes.byref(code))
    finally:
        k32.CloseHandle(h)
    say('Sony\'s updater closed (exit %s) after %d s' % (code.value, time.time() - t0))
    return code.value


class _SHELLEXECUTEINFO(ctypes.Structure):
    _fields_ = [('cbSize', ctypes.c_ulong), ('fMask', ctypes.c_ulong), ('hwnd', ctypes.c_void_p), ('lpVerb', ctypes.c_wchar_p),
                ('lpFile', ctypes.c_wchar_p), ('lpParameters', ctypes.c_wchar_p), ('lpDirectory', ctypes.c_wchar_p),
                ('nShow', ctypes.c_int), ('hInstApp', ctypes.c_void_p), ('lpIDList', ctypes.c_void_p), ('lpClass', ctypes.c_wchar_p),
                ('hkeyClass', ctypes.c_void_p), ('dwHotKey', ctypes.c_ulong), ('hIcon', ctypes.c_void_p), ('hProcess', ctypes.c_void_p)]


def shell_run(exe, cwd, params=None):
    """starts exe the way a double click does: Windows treats Sony's FWUpdater.exe as an installer (its name, no
    execution level in its manifest) and asks for permission, which a plain CreateProcess can't (error 740).
    Returns the process handle"""
    sei = _SHELLEXECUTEINFO(cbSize=ctypes.sizeof(_SHELLEXECUTEINFO), fMask=0x40, lpVerb='open', lpFile=exe,	# SEE_MASK_NOCLOSEPROCESS
                            lpParameters=params, lpDirectory=cwd, nShow=1)
    if not ctypes.windll.shell32.ShellExecuteExW(ctypes.byref(sei)) or not sei.hProcess:
        err = ctypes.GetLastError()
        if err == 1223:	# ERROR_CANCELLED: "No" in Windows' permission window
            raise InstallError('Windows asked for permission to run Sony\'s updater and it was not given. Try again and'
                               ' answer "Yes".',
                               'Windows pidió permiso para abrir el actualizador de Sony y no se lo diste. Probá de nuevo y'
                               ' respondé "Sí".')
        raise InstallError('could not start Sony\'s updater (error %d)' % err, 'No se pudo abrir el actualizador de Sony (error %d).' % err)
    return sei.hProcess


def main_intl(a, ask):
    did, info = find_intl()
    if not info:
        raise InstallError('no NWZ-A82x found over MTP. Connect it with USB and try again.',
                           'No encontré el NWZ-A82x. Conectalo por USB y probá de nuevo.')
    say('Walkman: %s firmware %s (MTP); homebrew %s%s' % (info['model'], info['firmware'], info['hbver'] or 'none',
                                                       ', the hook ran' if info['booted'] else ''))
    check_intl_model(info)
    folder, official = intl_updater(a.cache)
    hook = intl_hook_firmware(official)
    a2d = a2d_hb(official, build_hb.INTLKEY)
    if a.check:
        say('(check only: nothing written to the Walkman)'); return
    if a.uninstall:
        if not ask('Run Sony\'s updater with the official firmware?'):
            return
        disable_homebrew_mtp(did)
        run_sony_updater(folder, official)
        say('\nDone if Sony\'s updater said so: stock firmware. Delete HB whenever you like.')
        return
    copy_homebrew_mtp(did, a.hb, a2d)
    if info['booted'] and info['boot'] and not a.reflash:
        say('\nDone: homebrew updated (the hook firmware is already there).'); return
    if not ask('Run Sony\'s updater with the hook firmware? Follow its steps; keep the cable connected.'):
        return
    run_sony_updater(folder, hook)
    say('\nDone if Sony\'s updater said so. Unplug the Walkman; HOME for 3 s opens the player.')


# ---------- command line ----------

def main():
    ap = argparse.ArgumentParser(description='Walkman NW-A82x homebrew installer')
    ap.add_argument('--check', action='store_true', help='everything but writing to the Walkman')
    ap.add_argument('--uninstall', action='store_true')
    ap.add_argument('--firmware', action='store_true', help='update an older firmware to Sony\'s official 1.02')
    ap.add_argument('--drive')
    ap.add_argument('--hb', default=DEFAULT_HB)
    ap.add_argument('--cache', default=DEFAULT_CACHE)
    ap.add_argument('--yes', action='store_true', help='do not ask before flashing')
    ap.add_argument('--reflash', action='store_true', help='flash 1.02-41 even if the Walkman has it (to test the flashing)')
    ap.add_argument('--intl', action='store_true', help='an international NWZ-A82x (MTP, Sony\'s updater)')
    a = ap.parse_args()
    if sys.platform != 'win32':
        sys.exit('this installer runs on Windows (it talks to the Walkman with SCSI pass-through)')
    ask = lambda q: a.yes or input(q + ' Type "yes": ').strip().lower() == 'yes'
    if a.intl:
        try:
            main_intl(a, ask)
        except InstallError as e:
            sys.exit('\nERROR: %s' % e)
        return
    try:
        drive, info = find_walkman(a.drive)
        say('Walkman: %s firmware %s-%s on %s' % (info['product'], info['rev'], info['subrev'], drive))
        check_model(info)
        official = official_firmware(a.cache)
        if a.firmware:
            if info['rev'] == '1.02':
                say('already 1.02: nothing to do'); return
            if not a.check and ask('Flash Sony\'s official firmware 1.02?'):
                flash(drive, official, OFFICIAL_MD5, '1.02', '00')
                say('\nDone: official firmware 1.02. Now run the installer again to install the homebrew.')
            return
        if info['rev'] != '1.02':
            raise InstallError('firmware %s: update it to 1.02 first (python install.py --firmware)' % info['rev'])
        hook = hook_firmware(official)
        a2d = a2d_hb(official)
        if a.uninstall:
            if a.check:
                say('(check only: would flash the official firmware and remove HB\\boot.sh)'); return
            if not ask('Flash Sony\'s official firmware back?'):
                return
            disable_homebrew(drive)
            if info['subrev'] != '00':
                flash(drive, official, OFFICIAL_MD5, '1.02', '00')
            say('\nDone: stock firmware. Delete %s\\HB whenever you like.' % drive)
            return
        need_flash = info['subrev'] != HOOK_SUBREV or a.reflash
        if a.check:
            say('(check only: nothing written to the Walkman)')
            say('would copy %s to %s\\HB, then %s' % (a.hb, drive, 'flash 1.02-41' if need_flash else 'skip the flash (already 1.02-41)'))
            return
        copy_homebrew(drive, a.hb, a2d)	# first: the boot after the flash then finds it
        if need_flash:
            say('\nThe Walkman needs the hook firmware (1.02-41). It flashes in about a minute; the battery must be charged'
                ' and the cable must stay connected. Sony\'s updater restores the stock firmware at any time.')
            if not ask('Flash it now?'):
                return
            flash(drive, hook, HOOK_MD5, '1.02', HOOK_SUBREV)
            say('firmware 1.02-41 installed')
        say('\nDone. Unplug the Walkman; HOME for 3 s switches between Sony\'s UI and the player'
            ' (the first start asks for the language).')
    except InstallError as e:
        sys.exit('\nERROR: %s' % e)


if __name__ == '__main__':
    main()
