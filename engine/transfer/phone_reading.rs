//! Single-use form input and companion reading are separate channels.
//! Only the reader can choose a source, execute its rule and confirm success.
use axum::extract::{ConnectInfo, Request, State};
use axum::http::{header, StatusCode};
use axum::response::IntoResponse;
use axum::{routing::post, Router};
use base64::{engine::general_purpose::URL_SAFE_NO_PAD, Engine};
use rand::{rngs::OsRng, RngCore};
use ring::aead::{Aad, LessSafeKey, Nonce, UnboundKey, AES_256_GCM};
use serde::Deserialize;
use serde_json::{json, Value};
use std::error::Error;
use std::io::{self, Write};
use std::net::{Ipv4Addr, SocketAddr};
use std::sync::Arc;
use tokio::net::TcpListener;
use tokio::signal::unix::Signal;
use tokio::sync::{oneshot, watch, Mutex, Semaphore};
use tokio::time::{sleep_until, timeout, Duration, Instant};

const MAX_MESSAGE: usize = 100 * 1024;
const PAIRING: Duration = Duration::from_secs(165);
const IDLE: Duration = Duration::from_secs(35);
const LIFETIME: Duration = Duration::from_secs(3600);

pub(super) enum Mode {
    Reading { host: String, url: String },
    Input { source: String, revision: String, login: bool },
}

impl Mode {
    fn input(&self) -> bool { matches!(self, Self::Input { .. }) }

    fn request(&self) -> &'static [u8] {
        if self.input() { b"kl-input-request-v1" } else { b"kl-reading-request-v1" }
    }

    fn response(&self) -> &'static [u8] {
        if self.input() { b"kl-input-response-v1" } else { b"kl-reading-response-v1" }
    }
}

#[derive(Deserialize)]
#[serde(tag = "op", rename_all = "lowercase", deny_unknown_fields)]
enum Message {
    Start { seq: u64 },
    Ping { seq: u64 },
    Chapter { seq: u64, title: String, text: String },
    Shelf { seq: u64, books: Vec<crate::phone_shelf::Selection> },
    Fill { seq: u64, account: String, password: String },
    Login { seq: u64, account: String, password: String },
    Stop { seq: u64 },
}

struct Channel {
    endpoint: SocketAddr,
    network: u32,
    mask: u32,
    key: LessSafeKey,
    mode: Mode,
    // Bound in-flight allocations on low-memory readers before reading bodies.
    slots: Semaphore,
    peer: Mutex<Option<(Ipv4Addr, u64)>>,
    limit: Instant,
    expires: watch::Sender<Option<Instant>>,
}

fn emit(event: Value) -> io::Result<()> {
    let mut output = io::stdout().lock();
    writeln!(output, "{event}")?;
    output.flush()
}

impl Channel {
    fn open(&self, mut bytes: Vec<u8>) -> Result<Message, StatusCode> {
        if bytes.len() < 12 + AES_256_GCM.tag_len() {
            return Err(StatusCode::BAD_REQUEST);
        }
        let (iv, ciphertext) = bytes.split_at_mut(12);
        let nonce = Nonce::try_assume_unique_for_key(iv).map_err(|_| StatusCode::BAD_REQUEST)?;
        let plain = self.key.open_in_place(nonce, Aad::from(self.mode.request()), ciphertext)
            .map_err(|_| StatusCode::FORBIDDEN)?;
        let message = serde_json::from_slice(&*plain).map_err(|_| StatusCode::BAD_REQUEST);
        plain.fill(0);
        message
    }

    fn seal(&self, value: Value) -> Result<Vec<u8>, StatusCode> {
        let iv = &mut [0; 12];
        OsRng.try_fill_bytes(iv).map_err(|_| StatusCode::INTERNAL_SERVER_ERROR)?;
        let mut body = value.to_string().into_bytes();
        self.key.seal_in_place_append_tag(Nonce::assume_unique_for_key(*iv),
            Aad::from(self.mode.response()), &mut body).map_err(|_| StatusCode::INTERNAL_SERVER_ERROR)?;
        let mut packet = iv.to_vec();
        packet.extend_from_slice(&body);
        Ok(packet)
    }

    async fn accept(&self, ip: Ipv4Addr, message: Message, supports_login: bool) -> Result<Vec<u8>, StatusCode> {
        let mut peer = self.peer.lock().await;
        let now = Instant::now();
        if !self.expires.borrow().is_some_and(|deadline| now < deadline) {
            return Err(StatusCode::GONE);
        }
        // Pin only after authenticating the first message. Require each
        // counter exactly once, including heartbeats and the final stop.
        let seq = match *peer {
            None => 1,
            Some((client, last)) if client == ip => last + 1,
            _ => return Err(StatusCode::FORBIDDEN),
        };
        let mut response = json!({"ok":true,"seq":seq});
        let login = matches!(message, Message::Login { .. });
        if login && !matches!(self.mode, Mode::Input { login: true, .. }) {
            return Err(StatusCode::CONFLICT);
        }
        let mut expires = Some((now + IDLE).min(self.limit));
        let event = match message {
            Message::Start { seq: 1 } if seq == 1 => {
                match &self.mode {
                    Mode::Reading { host, url } => {
                        response["host"] = json!(host);
                        response["url"] = json!(url);
                        response["shelfVersion"] = json!(1);
                    }
                    Mode::Input { source, revision, login } => {
                        response["source"] = json!(source);
                        response["revision"] = json!(revision);
                        // Older apps require exactly four fields in the pairing response.
                        if *login && supports_login { response["login"] = json!(true); }
                        expires = Some(now + PAIRING);
                    }
                }
                Some(json!({"type":"connected"}))
            }
            Message::Fill { seq: 2, account, password } |
            Message::Login { seq: 2, account, password } if self.mode.input() && seq == 2 => {
                if [&account, &password].iter().any(|v|
                    v.len() > 1024 || v.trim().is_empty() || v.chars().any(char::is_control)) {
                    return Err(StatusCode::BAD_REQUEST);
                }
                expires = None;
                // Private pipe only. The phone cannot select a source action.
                let kind = if login { "login" } else { "fill" };
                Some(json!({"type":kind,"account":account,"password":password}))
            }
            Message::Ping { seq: n } if !self.mode.input() && seq > 1 && seq == n => None,
            Message::Shelf { seq: n, books } if !self.mode.input() && seq > 1 && seq == n => {
                if !crate::phone_shelf::valid(&books) {
                    return Err(StatusCode::BAD_REQUEST);
                }
                // End the phone connection before any source rule runs. Only
                // the local confirmation screen can start a separate worker.
                expires = None;
                Some(json!({"type":"shelf","books":books}))
            }
            Message::Chapter { seq: n, title, text } if !self.mode.input() && seq > 1 && seq == n => {
                if title.len() > 512 || text.len() > 80 * 1024 || title.trim().is_empty()
                    || text.trim().is_empty() || title.chars().any(char::is_control)
                    || text.chars().any(|c| c.is_control() && c != '\n') {
                    return Err(StatusCode::BAD_REQUEST);
                }
                Some(json!({"type":"chapter","title":title,"text":text}))
            }
            Message::Stop { seq: n } if seq > 1 && seq == n => {
                expires = None;
                None
            }
            _ => return Err(StatusCode::CONFLICT),
        };
        // Commit the counter before handing the form to the reader. A lost
        // response must never make a second submission possible.
        *peer = Some((ip, seq));
        if let Some(event) = event {
            emit(event).map_err(|_| StatusCode::INTERNAL_SERVER_ERROR)?;
        }
        if login {
            self.expires.send_replace(Some(now + IDLE));
            response["result"] = json!(match timeout(Duration::from_secs(31),
                    crate::upload::reader_verdict(false)).await {
                Ok(Ok(b'Y')) => "verified",
                Ok(Ok(b'N')) => "unverified",
                // The original login job is still waiting for user input on
                // Kindle. No challenge data or further input crosses this link.
                Ok(Ok(b'C')) => "continueOnKindle",
                _ => "unknown",
            });
        }
        self.expires.send_replace(expires);
        self.seal(response)
    }
}

async fn receive(State(channel): State<Arc<Channel>>, ConnectInfo(peer): ConnectInfo<SocketAddr>,
                 request: Request) -> Result<impl IntoResponse, StatusCode> {
    let SocketAddr::V4(peer) = peer else { return Err(StatusCode::FORBIDDEN) };
    let ip = *peer.ip();
    let headers = request.headers();
    let authority = channel.endpoint.to_string();
    if u32::from(ip) & channel.mask != channel.network
        || headers.get(header::HOST).is_none_or(|v| v.as_bytes() != authority.as_bytes())
        || headers.get(header::ORIGIN).is_none_or(|v| v.as_bytes() != format!("http://{authority}").as_bytes())
        || headers.get(header::CONTENT_TYPE).is_none_or(|v| v != "application/octet-stream")
        || headers.contains_key(header::TRANSFER_ENCODING)
        || headers.contains_key(header::CONTENT_ENCODING) {
        return Err(StatusCode::FORBIDDEN);
    }
    let supports_login = headers.get("x-kindle-login").is_some_and(|v| v == "1");
    let len = headers.get(header::CONTENT_LENGTH).and_then(|v| v.to_str().ok())
        .and_then(|v| v.parse::<usize>().ok()).ok_or(StatusCode::LENGTH_REQUIRED)?;
    let limit = if channel.mode.input() { 8192 } else { MAX_MESSAGE };
    if len > limit { return Err(StatusCode::PAYLOAD_TOO_LARGE); }
    let _slot = channel.slots.try_acquire().map_err(|_| StatusCode::TOO_MANY_REQUESTS)?;
    let body = timeout(Duration::from_secs(8), axum::body::to_bytes(request.into_body(), limit))
        .await.map_err(|_| StatusCode::REQUEST_TIMEOUT)?.map_err(|_| StatusCode::BAD_REQUEST)?;
    let message = channel.open(body.to_vec())?;
    let ack = channel.accept(ip, message, supports_login).await?;
    Ok(([(header::CACHE_CONTROL, "no-store")], ack))
}

pub(super) async fn serve(listener: TcpListener, address: Ipv4Addr, mask: u32,
                          mode: Mode, mut stop: Signal) -> Result<Value, Box<dyn Error>> {
    let endpoint = listener.local_addr()?;
    let mut secret = [0; 32];
    OsRng.try_fill_bytes(&mut secret)?;
    let key = UnboundKey::new(&AES_256_GCM, &secret).map_err(|_| "reading session unavailable")?;
    let now = Instant::now();
    let (expires, mut activity) = watch::channel(Some(now + PAIRING));
    let path = if mode.input() { "/input" } else { "/reading" };
    let channel = Arc::new(Channel {
        endpoint, network: u32::from(address) & mask, mask, key: LessSafeKey::new(key),
        mode, slots: Semaphore::new(2),
        peer: Mutex::new(None), limit: now + LIFETIME, expires,
    });
    let router = Router::new().route(path, post(receive)).with_state(channel.clone());
    let service = router.into_make_service_with_connect_info::<SocketAddr>();
    // The secret goes only down the private reader pipe for display as a
    // one-time QR fragment. It never appears in an HTTP header or path.
    emit(json!({"type":"ready","address":format!("http://{endpoint}"),"key":URL_SAFE_NO_PAD.encode(secret)}))?;
    let (shutdown, closing) = oneshot::channel();
    let mut task = tokio::spawn(async move {
        axum::serve(listener, service).with_graceful_shutdown(async { let _ = closing.await; }).await
    });
    loop {
        let Some(deadline) = *activity.borrow_and_update() else { break };
        tokio::select! {
            _ = activity.changed() => continue,
            _ = stop.recv() => break,
            _ = sleep_until(deadline) => {
                let _guard = channel.peer.lock().await;
                if *activity.borrow() != Some(deadline) { continue; }
                break;
            }
            result = &mut task => { result??; return Err("reading listener closed".into()); }
        }
    }
    channel.expires.send_replace(None);
    let _ = shutdown.send(());
    // An idle connection must not hold the reader or the Wi-Fi lock open.
    if timeout(Duration::from_millis(400), &mut task).await.is_err() {
        task.abort();
    }
    Ok(json!({"confirmed":false}))
}
