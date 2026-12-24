"""Bounded native accessibility reads when a playing video prevents idle dumps.

The shipped reader only exports the live tree. It never navigates, enters
credentials, changes an Android user, or decides whether an account is valid.
"""
import base64
import hashlib
import re
import uuid
from pathlib import Path
from types import SimpleNamespace

from app.services.vmos_cloud import VMOSCloudError
from app.services.vmos_android_profiles import foreground_profile

NERRA_NATIVE_HASH = '4f30a82a17de46d6189900cb2a32d19db94d2d0e5381731a0ddc708b1e60a127'
NERRA_NATIVE_JAR = '/data/local/tmp/nerra-ui-snapshot-' + NERRA_NATIVE_HASH[:12] + '.jar'
_ASSET = Path(__file__).with_name('assets') / 'nerra-ui-snapshot.jar'
_SUPPORTED = {'com.instagram.android', 'com.zhiliaoapp.musically', 'com.ss.android.ugc.trill'}


async def _ensure_reader(vmos, pad):
    checked = await vmos.phone_command(pad, 'if test -f ' + NERRA_NATIVE_JAR + '; then sha256sum ' + NERRA_NATIVE_JAR + '; fi')
    if checked.strip():
        if checked.split()[0] != NERRA_NATIVE_HASH:
            raise VMOSCloudError('Native snapshot reader checksum mismatch')
        return
    artifact = _ASSET.read_bytes()
    if len(artifact) > 32768 or hashlib.sha256(artifact).hexdigest() != NERRA_NATIVE_HASH:
        raise VMOSCloudError('Native snapshot reader asset is invalid')
    temporary = '/data/local/tmp/nerra-reader-' + uuid.uuid4().hex
    encoded = base64.b64encode(artifact).decode('ascii')
    try:
        for offset in range(0, len(encoded), 1300):
            await vmos.phone_command(pad, 'umask 077; printf %s ' + encoded[offset:offset+1300] + ' >> ' + temporary + '.b64')
        # Never replace an existing reader or reuse a partial shared file.
        command = ('umask 077; base64 -d ' + temporary + '.b64 > ' + temporary + '.jar && '
                   'if ! test -e ' + NERRA_NATIVE_JAR + '; then mv -n ' + temporary + '.jar ' + NERRA_NATIVE_JAR + '; fi; '
                   'sha256sum ' + NERRA_NATIVE_JAR)
        checked = await vmos.phone_command(pad, command)
        if not checked.split() or checked.split()[0] != NERRA_NATIVE_HASH:
            raise VMOSCloudError('Native snapshot reader installation was not verified')
    finally:
        await vmos.phone_command(pad, 'rm -f ' + temporary + '.b64 ' + temporary + '.jar')


async def read_busy_nodes(vmos, pad_code, package):
    if package not in _SUPPORTED:
        return None
    android_user = await foreground_profile(vmos, pad_code, package)
    if android_user is None:
        return None
    readers = getattr(vmos, '_nerra_snapshot_readers', None)
    if readers is None:
        readers = vmos._nerra_snapshot_readers = {}
    key = (pad_code, package, android_user)
    reader = readers.get(key)
    if reader is None:
        await _ensure_reader(vmos, pad_code)
        reader = readers[key] = SimpleNamespace(vmos=vmos, pad_code=pad_code,
            package_name=package, android_user_id=android_user)
    nodes = await fresh_native_nodes(reader)
    if await foreground_profile(vmos, pad_code, package) != android_user:
        raise VMOSCloudError('Native snapshot foreground changed')
    return [node for node in nodes if node.get('package') == package]


async def fresh_native_nodes(self):
    """Export one live, bounded tree without waiting for video playback to idle."""
    import zlib
    import xml.etree.ElementTree as ET

    if (self.package_name not in _SUPPORTED
            or type(self.android_user_id) is not int or self.android_user_id < 0):
        raise VMOSCloudError('Native snapshot binding is invalid')
    path = '/data/local/tmp/nerra-native-' + uuid.uuid4().hex
    cleanup = 'rm -f ' + path + '.xml ' + path + '.b64 ' + path + '.out ' + path + '.err'
    cleaned = False
    async def command(value):
        return await self.vmos.phone_command(self.pad_code, value)
    try:
        read = (f'CLASSPATH=/system/framework/uiautomator.jar:{NERRA_NATIVE_JAR} '
                f'timeout 15 app_process /system/bin NerraSnapshot {path}.xml')
        # Managed profiles share a foreground parent user. Bind to the actual
        # resumed activity's user/package, before and after the capture.
        foreground = ("dumpsys activity activities | grep topResumedActivity | tail -1"
                      f" | grep -Fc ' u{self.android_user_id} {self.package_name}/'")
        focused = f'[ "$({foreground})" = 1 ]'
        guard = (focused + ' && '
                 f'[ "$(sha256sum {NERRA_NATIVE_JAR} | cut -c 1-64)" = {NERRA_NATIVE_HASH} ]')
        script = (f'umask 077; if {guard} && {read} >{path}.out 2>{path}.err '
                  f'&& {focused}; then '
                  f"gzip -c {path}.xml | base64 | tr -d '\\r\\n' >{path}.b64; "
                  f'wc -c {path}.b64; head -c 1800 {path}.b64; '
                  f'if [ "$(wc -c < {path}.b64)" -le 1800 ]; then {cleanup}; fi; '
                  f'else {cleanup}; printf NERRA_NATIVE_UNAVAILABLE; fi')
        raw = await command(script)
        header, _, encoded = raw.partition("\n")
        if not re.match(r"^\d+\s", header):
            raise VMOSCloudError('Native snapshot unavailable')
        size = int(header.split()[0]);encoded = ''.join(encoded.split())
        if not 0 < size <= 64000:
            raise VMOSCloudError('Native snapshot too large')
        cleaned = size <= 1800
        while len(encoded) < size:
            final = len(encoded) + 1800 >= size
            chunk = await command(f'dd if={path}.b64 bs=1 skip={len(encoded)} count=1800 2>/dev/null'
                                  + ('; ' + cleanup if final else ''))
            chunk = ''.join(chunk.split())
            if not chunk:
                raise VMOSCloudError('Native snapshot transport incomplete')
            encoded += chunk
            if final:cleaned = True
        if len(encoded) != size:
            raise VMOSCloudError('Native snapshot transport length mismatch')
        decoder = zlib.decompressobj(16 + zlib.MAX_WBITS)
        decoded = decoder.decompress(base64.b64decode(encoded, validate=True), 2 * 1024 * 1024)
        if not decoder.eof:
            raise VMOSCloudError('Native snapshot expansion exceeded limit')
        root = ET.fromstring(decoded);nodes = [];pending = [(root, False)]
        while pending:
            element, disabled = pending.pop()
            disabled = disabled or element.get('enabled') == 'false'
            if element.tag == 'node' and element.get('package') == self.package_name:
                node = dict(element.attrib)
                if disabled:node['enabled'] = 'false'
                nodes.append(node)
            pending.extend((child, disabled) for child in reversed(list(element)))
        if not nodes:
            raise VMOSCloudError('Native snapshot contains no target app')
        return nodes
    except (ValueError, IndexError, zlib.error, ET.ParseError):
        raise VMOSCloudError('Native snapshot invalid') from None
    finally:
        if not cleaned:
            await command(cleanup)
