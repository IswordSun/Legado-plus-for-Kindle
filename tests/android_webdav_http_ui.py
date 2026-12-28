"""Exercise Android's WebDAV HTTP opt-in with an offline AVD and a fake account."""
from pathlib import Path
import time
import ssl

from android_webdav_replay import OTHER, OTHER_URL, LIBRARY, phone
from android_companion_replay import LAB
from android_groups_ui import PACKAGE, adb, control, launch, nodes, reverse, server, tap, verify_emulator

OUT = Path(".build/lifecycle-evidence/android-webdav-http")
DISABLED = "此地址使用 HTTP，请先打开「允许 HTTP」或改用 HTTPS"
OK = "WebDAV 连接正常，未更改云端内容"


def snap(name):
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / (name+".png")).write_bytes(adb("exec-out", "screencap", "-p"))


def screen():
    adb("shell", "am", "force-stop", PACKAGE)
    launch()
    tap("我的")
    tap("WebDAV")


def enter(title, value, previous=""):
    point = next(pt for n, pt in nodes() if n.get("class") == "android.widget.EditText"
                 and n.get("content-desc") == title)
    adb("shell", "input", "tap", *point)
    if previous:
        adb("shell", "input", "keyevent", "KEYCODE_MOVE_END", *(["KEYCODE_DEL"]*len(previous)))
    adb("shell", "input", "text", value)


def check_switch(enabled):
    toggle = next(n for n, _ in nodes() if n.get("text") == "允许 HTTP")
    assert toggle.get("checked") == str(enabled).lower(), toggle.attrib


def https_check():
    # Only the lab manifest trusts this local CA, and only for localhost.
    with server() as dav, reverse(dav.server_port):
        tls=ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        tls.load_cert_chain(LAB / "site.crt", LAB / "site.key")
        dav.socket=tls.wrap_socket(dav.socket,server_side=True)
        screen()
        enter("服务器地址", f"https://localhost:{dav.server_port}/dav/")
        enter("账号", "reader")
        enter("密码", "example")
        tap("测试连接")
        control(OK)
        check_switch(False)
        assert dav.calls == [("PROPFIND", "/dav/", 207)], dav.calls
        print("PASS HTTPS probe with HTTP disabled", flush=True)


def run():
    verify_emulator()
    assert PACKAGE == "org.legado.plus.lab"
    assert b"Success" in adb("shell", "pm", "clear", PACKAGE)
    with server(nutstore=True) as dav, reverse(dav.server_port):
        url = f"http://localhost:{dav.server_port}/dav"
        launch()
        phone(dav,"import",id=OTHER_URL,raw=OTHER,local=True)
        screen()
        check_switch(False)
        enter("服务器地址", url)
        enter("账号", "reader")
        enter("密码", "example")
        tap("测试连接")
        control(DISABLED)
        assert not dav.calls
        tap("允许 HTTP")
        tap("取消")
        check_switch(False)
        tap("连接并同步")
        control(DISABLED)
        assert not dav.calls
        print("PASS no requests without consent", flush=True)
        tap("允许 HTTP")
        tap("允许")
        check_switch(True)
        tap("测试连接")
        control(OK)
        assert dav.calls == [("PROPFIND", "/dav/", 207)], dav.calls
        snap("probe")
        print("PASS read-only probe by hostname and port", flush=True)
        tap("连接并同步")
        end = time.monotonic()+16
        while time.monotonic()<end:
            if any(n.get("text","").startswith("已同步") for n,_ in nodes()):
                break
        else:
            raise AssertionError(("manual sync failed",dav.calls, [n.get("text") for n,_ in nodes()]))
        assert any(m=="GET" for m,_,_ in dav.calls)
        assert OTHER.encode() in dav.files.values() and LIBRARY in dav.files, dav.calls
        snap("saved")
        print("PASS manual sync",len(dav.calls),flush=True)
        before = len(dav.calls)
        screen()
        check_switch(True)
        assert any(m=="GET" for m,_,_ in dav.calls[before:]), dav.calls[before:]
        print("PASS cold-start auto sync", flush=True)
        tap("测试连接")
        control(OK)
        enter("服务器地址", url+"/other/", url+"/")
        before = len(dav.calls)
        tap("测试连接")
        control(DISABLED)
        check_switch(False)
        assert len(dav.calls)==before
        print("PASS no consent transfer to new address", flush=True)
        screen()
        check_switch(True)
        tap("允许 HTTP")
        control(DISABLED)
        check_switch(False)
        before=len(dav.calls)
        screen()
        check_switch(False)
        tap("测试连接")
        control(DISABLED)
        assert len(dav.calls)==before, dav.calls[before:]
        snap("disabled")
        print("PASS revocation blocks cold-start auto sync and manual probe", flush=True)
    assert b"Success" in adb("shell", "pm", "clear", PACKAGE)
    https_check()


if __name__=="__main__":
    try:
        run()
    except Exception:
        if PACKAGE=="org.legado.plus.lab":
            verify_emulator()
            snap("failure")
        raise
