"""Adversarial data, independent sync and account isolation in the disposable lab."""
from hashlib import sha256
import json
from android_groups_replay import SHELF, android, initialize, organize, phone
from android_companion_replay import ENTRY, PACKAGE, adb, reverse
from android_webdav_guest import Dav, server


class RacingDav(Dav):
    def dispatch(self, path, body):
        remote=self.server
        if self.command=="PUT" and path==SHELF and remote.conflict:
            # Another client's rule update lands between the phone's GET and PUT.
            replace(remote, remote.conflict)
            remote.conflict=None
        super().dispatch(path, body)

    def reply(self, status, body=b"", **headers):
        if (self.command=="PUT" and self.path==SHELF and status==204 and self.server.drop):
            self.server.drop=False
            self.server.calls.append(("PUT",SHELF,status))
            self.close_connection=True
            return
        super().reply(status,body,**headers)


def replace(dav, data):
    dav.files[SHELF]=data
    dav.etags[SHELF]="revision-"+sha256(data).hexdigest()


def scopes(dav, enabled=True):
    return phone(dav,"connect",auto=False,groups=enabled,library=False,annotations=False,stats=not enabled)


def first_connection(a,b):
    class Reject(Dav):
        def dispatch(self, path, body):
            self.reply(403)
    a.RequestHandlerClass=Reject
    group=phone(a,"offlineGroup",name="本机记录")["movedTo"]
    phone(a,"connect",auto=False,groups=True,library=False,annotations=False,stats=False,expect=False)
    android(a,{group:("本机记录",set(),False)})
    organize(a,"rename",group=group,name="保留",local=True)
    adb("shell","am","force-stop",PACKAGE)
    adb("shell","am","start","-W","-n",f"{PACKAGE}/{ENTRY}")
    scopes(b,False)
    assert SHELF not in b.files
    android(b,{group:("保留",set(),False)})
    scopes(b)
    assert json.loads(b.files[SHELF])["organization"]["groups"][group]["value"]=="保留"
    a.RequestHandlerClass=Dav
    scopes(a)
    android(a,{})
    assert SHELF not in a.files
    scopes(b)
    android(b,{group:("保留",set(),False)})
    print("PASS first connection rejected, offline edits retained through restart, migrated only to opted-in account")


def run(a,b):
    a.RequestHandlerClass=RacingDav
    a.conflict=None
    a.drop=False
    scopes(a)
    group=organize(a,"create",name="小组")["movedTo"]
    assert json.loads(a.files[SHELF])["sources"]=={}
    doc=json.loads(a.files[SHELF])
    # The source payload contains syntax used by scripted rules and an integer
    # that can lose precision when converted through a Java double.
    rule={"bookSourceName":"虚构回放","bookSourceUrl":"https://example.test",
          "jsLib":'f("}\\x01{")', "ruleSearch":{"name":"$.name"},
          "bookSourceType":0,"metadata":[True, None, 18446744073709551614]}
    raw=json.dumps({rule["bookSourceUrl"]:rule},ensure_ascii=False,indent=2).encode()
    a.conflict=b'{"sources":'+raw+b',"organization":'+json.dumps(doc["organization"]).encode()+b'}'
    start=len(a.calls)
    organize(a,"rename",group=group,name="夜读")
    assert raw in a.files[SHELF]
    assert [(m,s) for m,p,s in a.calls[start:]]==[("GET",200),("PUT",412),("GET",200),("PUT",204)]
    a.drop=True
    start=len(a.calls)
    organize(a,"set_group_pinned",group=group,enabled=True)
    assert raw in a.files[SHELF] and not a.drop
    assert [(m,s) for m,p,s in a.calls[start:]]==[("GET",200),("PUT",204),("GET",200)]
    assert all(p==SHELF or m=="MKCOL" for m,p,s in a.calls)
    print("PASS groups-only sync, concurrent source change, raw rule preservation, lost PUT acknowledgement")

    scopes(a,False)
    start=len(a.calls)
    organize(a,"rename",group=group,name="远航")
    assert not any(p==SHELF for m,p,s in a.calls[start:])
    android(a,{group:("远航",set(),True)})
    scopes(b)
    android(b,{})
    assert SHELF not in b.files
    separate=organize(b,"create",name="第二个账号")["movedTo"]
    scopes(a)
    android(a,{group:("远航",set(),True)})
    assert raw in a.files[SHELF] and separate.encode() not in a.files[SHELF]
    assert json.loads(a.files[SHELF])["organization"]["groups"][group]["value"]=="远航"
    print("PASS local edits while disabled, catch-up on enable, accounts isolated")

    healthy=a.files[SHELF]
    bad=[
        healthy+b"!",
        healthy.replace(b'"revision":',b'"revision":0,"revision":',1),
        healthy.replace(b'"revision":',b'"revision":"2","ignored":',1),
        healthy.replace(b'"value":true',b'"value":"true"',1),
        healthy.replace(group.encode(),b"NOT-AN-ID",1),
        healthy.replace(b'"members":{}',b'"members":{"'+b'b'*32+b'":{}}',1),
        healthy.replace(b'"bookSourceUrl": "https://example.test"',b'"bookSourceUrl": "https://other.test"',1),
        healthy.replace(b'"sources":',b'"sources":{},"sources":',1),
        healthy.replace(b'"groups":',b'"unknown":true,"groups":',1),
    ]
    assert len(set(bad+[healthy]))==len(bad)+1
    organize(a,"rename",group=group,name="回家",local=True)
    for blob in bad:
        with a.lock:
            replace(a,blob)
        start=len(a.calls)
        result=phone(a,"sync",expect=False)
        assert "分组未同步" in result["status"] and a.files[SHELF]==blob
        assert a.calls[start:]==[("GET",SHELF,200)]
        android(a,{group:("回家",set(),True)})
    with a.lock:
        replace(a,healthy)
    phone(a,"sync")
    assert json.loads(a.files[SHELF])["organization"]["groups"][group]["value"]=="回家"
    assert raw in a.files[SHELF]
    print("PASS",len(bad),"invalid payloads preserved, pending edits recovered")


if __name__=="__main__":
    initialize()
    with server(nutstore=True) as a, server(nutstore=True) as b, reverse(a.server_port), reverse(b.server_port):
        first_connection(a,b)
    initialize()
    with server(nutstore=True) as a, server(nutstore=True) as b, reverse(a.server_port), reverse(b.server_port):
        run(a,b)
