"""Build a test-only worker. Never install its CA or stage it for a release.

    python3 tests/site_cookie_fixture.py
    python3 tests/site_cookie_replay.py .build/site-cookie/host/kindle-worker --certs .build/site-cookie

For emulation pass the build-worker.sh target and use the same fixture directory.
"""
import argparse
import os
from pathlib import Path
import shutil
import subprocess

ROOT = Path(__file__).resolve().parents[1]
FIXTURE = ROOT/'.build'/'site-cookie'


def fixture_addresses(source):
    # Only the disposable worker trusts this CA. Exercise DNS pinning and TLS
    # through guest loopback without opening the production address filter.
    resolver = 'fn public_script_addr(host: &str) -> Option<SocketAddr> {'
    profile = 'fn trusted_classic(page: &Url, url: &Url, anonymous: bool) -> bool {'
    if source.count(resolver) != 1 or source.count(profile) != 1:
        raise ValueError("missing test asset resolver")
    # Replace both complete bodies. This worker cannot select a production
    # profile or resolve third-party scripts outside the loopback test site.
    def replace_body(text, signature, body):
        start = text.index(signature) + len(signature)
        return text[:start] + body + text[text.index('\n}', start):]

    source = replace_body(source, profile, '''
    page.scheme() == "https" && page.domain() == Some("login.example.invalid")
        && page.path() == "/main/writer/login" && page.query().is_none()
        && matches!((url.as_str(), anonymous),
            ("https://assets.example.invalid/part-0.js", false)
            | ("https://cdn.example.invalid/part-1.js", false)
            | ("https://guard.example.invalid/part-2.js", false)
            | ("https://privacy.example.invalid/part-3.js", false)
            | ("https://polyfill.example.invalid/part-4.js", true)
            | ("https://app.example.invalid/part-5.js", false)
            | ("https://app.example.invalid/part-6.js", false))''')
    return replace_body(source, resolver, '''
    if matches!(host, "login.example.invalid" | "identity.example.invalid" |
        "consent.example.invalid" | "library.example.invalid") {
        return "127.0.0.1:0".parse().ok();
    }
    if matches!(host, "assets.example.invalid" | "cdn.example.invalid" |
        "guard.example.invalid" | "privacy.example.invalid" |
        "polyfill.example.invalid" | "app.example.invalid") {
        return "127.0.0.1:443".parse().ok();
    }
    None''')


def certificates(directory):
    def openssl(*args):
        subprocess.run(['openssl', *args], cwd=directory, check=True, stdout=subprocess.DEVNULL)

    hosts = ['login.example.invalid', 'identity.example.invalid',
             'consent.example.invalid', 'library.example.invalid']
    extensions = 'subjectAltName=' + ','.join('DNS:' + host for host in hosts)
    extensions += '\nbasicConstraints=CA:FALSE\nextendedKeyUsage=serverAuth\n'
    if (all((directory / name).is_file() for name in ('site.key', 'ca.crt', 'site.crt', 'extensions.cnf'))
            and (directory/'extensions.cnf').read_text() == extensions):
        if not subprocess.run(['openssl', 'x509', '-in', 'site.crt', '-checkend', '3600', '-noout'],
                              cwd=directory, stdout=subprocess.DEVNULL).returncode:
            return
    (directory/'extensions.cnf').write_text(extensions)
    openssl('req', '-x509', '-newkey', 'rsa:2048', '-nodes', '-days', '7',
            '-subj', '/CN=Kindle isolated test CA', '-keyout', 'ca.key', '-out', 'ca.crt',
            '-addext', 'basicConstraints=critical,CA:TRUE')
    openssl('req', '-newkey', 'rsa:2048', '-nodes', '-subj', '/CN=login.example.invalid',
            '-keyout', 'site.key', '-out', 'site.csr')
    openssl('x509', '-req', '-in', 'site.csr', '-CA', 'ca.crt', '-CAkey', 'ca.key',
            '-CAcreateserial', '-days', '6', '-extfile', 'extensions.cnf', '-out', 'site.crt')


def prepare():
    FIXTURE.mkdir(parents=True, exist_ok=True, mode=0o700)
    certificates(FIXTURE)
    # Isolate both the source checkout and all build products, including ARM
    # bin directories. Only borrow the pinned, checksum-verified archives.
    build = FIXTURE/'.build'
    build.mkdir(exist_ok=True)
    for pattern in ['legado-*.tar.gz', 'libmobi-*.tar.gz', 'mupdf-*-source.tar.gz']:
        for archive in (ROOT/'.build').glob(pattern):
            if not (build/archive.name).exists():
                shutil.copyfile(archive, build/archive.name)
    for folder in ['engine', 'scripts']:
        shutil.copytree(ROOT/folder, FIXTURE/folder, dirs_exist_ok=True)
    if not (FIXTURE/'native').exists():
        (FIXTURE/'native').symlink_to(ROOT/'native', target_is_directory=True)
    web = FIXTURE/'engine'/'sources'/'source_web.rs'
    web.write_text(fixture_addresses(web.read_text()))
    client = FIXTURE/'engine'/'sources'/'site_cookie.rs'
    template = client.read_text()
    assert template.count('.no_proxy()') == 1
    client.write_text(template.replace('.no_proxy()', '''.no_proxy()
                .tls_built_in_root_certs(false)
                .add_root_certificate(reqwest::Certificate::from_pem(include_bytes!("test-ca.crt")).unwrap())
                .resolve("login.example.invalid", "127.0.0.1:0".parse().unwrap())'''))
    worker = FIXTURE/'scripts'/'build-worker.sh'
    script = worker.read_text()
    copy = 'cp "$root/engine/sources/site_cookie.rs"'
    assert script.count(copy) == 1
    # Exercise authenticated search and chapter scripts after the browser
    # closes. Only this throwaway checkout trusts the fixture certificate.
    inject = '''cp "$root/ca.crt" "$checkout/crates/reader-core/src/test-ca.crt"
python3 - "$checkout/crates/reader-core/src" <<'PY'
from pathlib import Path
import sys
for name in ("crawler/http_client.rs", "parser/js.rs"):
    path = Path(sys.argv[1]) / name
    marker = "let mut builder = Client::builder()"
    text = path.read_text()
    assert text.count(marker) == 1
    if 'include_bytes!("../test-ca.crt")' not in text:
        path.write_text(text.replace(marker, marker + """
            .no_proxy()
            .tls_built_in_root_certs(false)
            .add_root_certificate(reqwest::Certificate::from_pem(include_bytes!("../test-ca.crt")).unwrap())
            .resolve("login.example.invalid", "127.0.0.1:0".parse().unwrap())
            .resolve("identity.example.invalid", "127.0.0.1:0".parse().unwrap())
            .resolve("consent.example.invalid", "127.0.0.1:0".parse().unwrap())
            .resolve("library.example.invalid", "127.0.0.1:0".parse().unwrap())"""))
PY
'''
    worker.write_text(script.replace(copy, inject + copy))


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('target', nargs='?', default='host',
                        choices=['host', 'armv7-unknown-linux-musleabi', 'armv7-unknown-linux-musleabihf'])
    args = parser.parse_args()
    os.umask(0o077)
    prepare()
    env = dict(os.environ, LEGADO_BUILD_DIR=str(FIXTURE/'.build'), CARGO_TARGET_DIR=str(FIXTURE/'target'),
               KL_FORM_DIAGNOSTICS='1')
    subprocess.run(['bash', FIXTURE/'scripts'/'build-worker.sh', args.target], env=env, check=True)
    if args.target == 'host':
        folder = FIXTURE/'target'/'release'/'examples'
        (FIXTURE/'host').mkdir(exist_ok=True)
        shutil.copy2(folder/'kindle-worker', FIXTURE/'host'/'kindle-worker')
