"""Replay Android authorizations on LegadoLab and a local isolated Kindle guest.

The two mobile websites use only the lab APK's localhost CA and loopback
forwarding. No real browser, account, external website or physical phone.
Set KL_PLUS_LAB=1 to enter the embedded assistant through the Plus lab home.
"""
from contextlib import contextmanager
from http.server import ThreadingHTTPServer
from io import BytesIO
import os
from pathlib import Path
import re
import secrets
import ssl
import subprocess
from threading import Thread
import time
from types import SimpleNamespace
from urllib.parse import urlsplit
from xml.etree import ElementTree
from PIL import Image

from browser_authorize_simulator import ROOT, arguments, check, exercise
from browser_extension_fixture import ConsentPage, PlainPage

PLUS_LAB = os.environ.get('KL_PLUS_LAB') == '1'
COMPANION = 'org.legado.companion'
PACKAGE = 'org.legado.plus.lab' if PLUS_LAB else COMPANION
ENTRY = 'org.legado.plus.HomeActivity' if PLUS_LAB else '.MainActivity'
# The two lab apps trust the same disposable localhost certificate.
ANDROID = Path(os.environ.get('KL_ANDROID_PROJECT', ROOT.parent / 'Legado-plus-for-Android'))
LAB = ANDROID.resolve() / '.build/android-companion/lab'


def adb(*args, data=None):
    return subprocess.run(['adb', '-s', 'emulator-5576', *args], input=data, capture_output=True,
                          timeout=10, check=True).stdout


def verify_emulator():
    check(adb('shell', 'getprop', 'ro.kernel.qemu').strip() == b'1' and
          adb('emu', 'avd', 'name').splitlines()[0].strip() == b'LegadoLab',
          'refusing to use any device except the disposable LegadoLab emulator')
    check(adb('shell', 'settings', 'get', 'global', 'airplane_mode_on').strip() == b'1',
          'enable airplane mode on the local Android test emulator first')


def start_pair(qr, *, source=None):
    # Standalone starts cold. Plus routes scans through the exported home
    # activity, including new intents received while the app is open.
    match = re.fullmatch(r'http://127\.0\.0\.1:([1-9][0-9]{0,4})/#'
                         r'(?:[0-9]{8}|(?:input1|read1)\.[A-Za-z0-9_-]{43})', qr)
    check(match and 1024 <= int(match[1]) <= 65535, 'invalid loopback pairing')
    # Bring Home back above an existing assistant before delivering the scan.
    # Without CLEAR_TOP, Android can just foreground the old task.
    start = 'am start --activity-clear-top --activity-single-top' if PLUS_LAB else 'am start -S'
    # Never pass this one-time value in host process arguments.
    target = ""
    if source is not None:
        check(PLUS_LAB and re.fullmatch(r'[\w ]{1,100}', source), 'invalid lab source')
        target = f" --es labSource '{source}'"
    command = f"{start} -n {PACKAGE}/{ENTRY} --es labPair '{qr}'{target}\n"
    adb('shell', '-T', data=command.encode())


def check_companion_activity(activity):
    # dumpsys abbreviates a class only if its package matches the app ID.
    component = f'{PACKAGE}/{COMPANION if PLUS_LAB else ""}.{activity}'
    tasks = adb('shell', 'dumpsys', 'activity', 'activities').decode(errors='replace')
    check(any('topResumedActivity=' in line and component in line.split()
              for line in tasks.splitlines()), 'expected the lab ' + activity)


def verify_stopped():
    # The integrated app runs its WebViews in a separate process. Checking
    # only the home process would leave independent Kindle reading unproven.
    processes = (PACKAGE, PACKAGE + ':assistant') if PLUS_LAB else (PACKAGE,)
    for process in processes:
        check(not adb('shell', f'pidof {process} || true').strip(), 'Android helper still running')


@contextmanager
def reverse(port):
    socket = f'tcp:{port}'
    adb('reverse', '--no-rebind', socket, socket)
    try:
        yield
    finally:
        adb('reverse', '--remove', socket)


@contextmanager
def reader_reverse(port):
    """Use for a whole disposable reader scenario, never an intermediate port."""
    check(PACKAGE == "org.legado.plus.lab", "Requires the isolated reader")
    verify_emulator()
    with reverse(port):
        try:
            yield
        finally:
            # Returning to the shelf starts an automatic sync. Stop only this
            # guest app before closing its forwarding rule. ADB 37 can abort
            # if a queued connection arrives while reverse --remove is running.
            adb("shell", "am", "force-stop", PACKAGE)
            verify_stopped()


class Mobile:
    def show(self, title, description, form='', marker='', consent=False):
        marker += ('<meta name="viewport" content="width=device-width,initial-scale=1">'
                   '<style>main{box-sizing:border-box;padding:24px!important}'
                   '#allow{background:#195249}#revisit{background:#185144}</style>')
        super().show(title, description, form, marker, consent)

    def end_headers(self):
        # Both independent fixture sites run on localhost. A browser shares
        # cookies across ports, so retire each fixture's cookie after use.
        if self.path == '/library' or self.path.startswith('/device/complete?'):
            path = '/' if self.path == '/library' else '/device/'
            self.send_header('Set-Cookie', f'demo=; Max-Age=0; Secure; HttpOnly; Path={path}')
        super().end_headers()


class MobileLogin(Mobile, PlainPage):
    pass


class MobileConsent(Mobile, ConsentPage):
    def page(self, title, action='', button='', approved=False):
        super().page(title, action, button, approved)
        if approved:
            self.server.complete = True


@contextmanager
def website(handler, device):
    tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    tls.load_cert_chain(LAB / 'site.crt', LAB / 'site.key')
    with ThreadingHTTPServer(('127.0.0.1', 0), handler) as site, reverse(site.server_port):
        site.socket = tls.wrap_socket(site.socket, server_side=True)
        site.host = f'localhost:{site.server_port}'
        site.origin = f'https://login.example.invalid:{site.server_port}'
        site.query = '?request=' + secrets.token_hex(16)
        site.device = device
        site.allowed = site.revisited = site.complete = False
        thread = Thread(target=site.serve_forever, daemon=True)
        thread.start()
        try:
            yield site
        finally:
            site.shutdown()
            thread.join(3)


def fixture_tap(action):
    # The test site has exactly one button per page. WebView sometimes omits
    # buttons from the accessibility tree. Each state has its own fill, so a
    # stale frame cannot accidentally receive the next tap.
    color = {'login': (24, 76, 57), 'allow': (25, 82, 73), 'revisit': (24, 81, 68)}[action]
    until = time.monotonic() + 8
    while time.monotonic() < until:
        frame = Image.open(BytesIO(adb('exec-out', 'screencap', '-p')))
        width, height = frame.size
        pixels = frame.load()
        rows = [y for y in range(height)
                if all(pixels[width*x//10, y][:3] == color for x in (2, 3, 7, 8))]
        if len(rows) >= height//30:
            check_companion_activity('LoginActivity')
            adb('shell', 'input', 'tap', str(width//2), str((rows[0]+rows[-1])//2))
            print('Fixture tap', action, flush=True)
            return
        time.sleep(.2)
    raise AssertionError('missing local page button: '+action)


def control(label, *, tap=False):
    """Select by visible text inside the tested package. Never persist a UI dump."""
    until = time.monotonic() + 9
    while time.monotonic() < until:
        # Android 15 may kill the one-shot dump process during UiAutomation
        # shutdown. Use a complete tree if available, otherwise retry.
        try:
            xml = adb('shell', '-tt', 'uiautomator dump /dev/tty')
        except subprocess.CalledProcessError as error:
            if error.returncode != 137:
                raise
            xml = error.stdout
        start, end = xml.find(b'<hierarchy'), xml.rfind(b'</hierarchy>')
        if 0 <= start < end:
            for node in ElementTree.fromstring(xml[start:end+len(b'</hierarchy>')]).iter('node'):
                if node.get('package') != PACKAGE or node.get('enabled') != 'true':
                    continue
                if label not in (node.get('text', '').strip(), node.get('content-desc', '').strip()):
                    continue
                left, top, right, bottom = map(int, re.findall(r'-?\d+', node.get('bounds')))
                if left >= right or top >= bottom:
                    continue
                if tap:
                    adb('shell', 'input', 'tap', str((left+right)//2), str((top+bottom)//2))
                print('Android UI:', label, flush=True)
                return
        time.sleep(.16)
    raise AssertionError(f'Android did not display {label}')


@contextmanager
def android_fixture(device, evidence):
    verify_emulator()
    if evidence:
        evidence.mkdir(parents=True, exist_ok=True)

    def screenshot(name):
        if evidence:
            (evidence / (name+'.png')).write_bytes(adb('exec-out', 'screencap', '-p'))

    with website(MobileLogin, device) as login, website(MobileConsent, device) as grant:
        def pair(address, code, *, approve):
            check(not getattr(device, 'approved', False) and not grant.allowed, 'unexpected prior approval')
            with reverse(urlsplit(address).port):
                start_pair(f'{address}/#{code}')
                control('打开授权网站', tap=True)
                fixture_tap('login')
                check(not getattr(device, 'approved', False), 'login alone must not grant device access')
                if approve:
                    fixture_tap('allow')
                else:
                    fixture_tap('revisit')
                # Android WebView may collapse static success pages into one
                # accessibility node. Check the protected GET at the server.
                until = time.monotonic() + 6
                while not (grant.complete if approve else login.revisited) and time.monotonic() < until:
                    time.sleep(.08)
                if approve:
                    check(grant.complete and grant.allowed and device.approved,
                          'no grant after explicit consent')
                else:
                    check(login.revisited and not getattr(device, 'approved', False),
                          'browser did not keep its private session')
                time.sleep(.35)
                screenshot('consent' if approve else 'phone-library')
                control('返回助手', tap=True)
                control('通知 Kindle 检查', tap=True)
                control('Kindle 已获授权' if approve else '仅限手机登录')
                screenshot('device-authorized' if approve else 'phone-only')
                print('Android confirmed', 'device grant' if approve else 'phone-only login', flush=True)

        yield SimpleNamespace(origin=login.origin, url=grant.origin + '/device/authorize' + grant.query,
                              visit=lambda address, code: pair(address, code, approve=False),
                              approve=lambda address, code: pair(address, code, approve=True))


if __name__ == '__main__':
    exercise(arguments(__doc__, companion=True), companion=android_fixture)
