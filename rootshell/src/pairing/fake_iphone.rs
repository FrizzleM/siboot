//! A fake iPhone for tests: the device's side of iOS 27's device-initiated
//! pair-setup, as Settings › Developer Mode › "Pair with …" drives it.
//!
//! In that conversation the device is the RPPairing "host" and SRP *client*:
//! it sends the handshake, M1, M3 (with the code the user typed) and M5 (its
//! own identity), and checks the accessory's proof (M4) and identity (M6).
//! siboot for Open Minis wrote it as the mirror of idevice's `PairableHost`
//! (the responder SideInstaller and StikDebug pair with), from idevice's
//! constants, with its own TLV8 and OPACK and idevice's SRP client: here it
//! pairs with siboot's host (host.rs) as a real iPhone would.

use base64::{engine::general_purpose::STANDARD as B64, Engine as _};
use chacha20poly1305::aead::{Aead, Payload};
use chacha20poly1305::{ChaCha20Poly1305, Key, KeyInit, Nonce};
use ed25519_dalek::{Signature, Signer, SigningKey, Verifier, VerifyingKey};
use hkdf::Hkdf;
use idevice_srp::{client::SrpClient, groups::G_3072};
use serde_json::{json, Value};
use sha2::Sha512;
use tokio::io::{AsyncRead, AsyncReadExt, AsyncWrite, AsyncWriteExt};

pub const NAME: &str = "Fake iPhone";
pub const MODEL: &str = "iPhone17,3";
pub const UDID: &str = "00008140-0001FAKE0000801C";
pub const ALT_IRK: [u8; 16] = *b"fake-iphone-irk!";

// TLV8 types (idevice's `PairingDataComponentType`).
const METHOD: u8 = 0x00;
const IDENTIFIER: u8 = 0x01;
const SALT: u8 = 0x02;
const PUBLIC_KEY: u8 = 0x03;
const PROOF: u8 = 0x04;
const ENCRYPTED: u8 = 0x05;
const STATE: u8 = 0x06;
const ERROR: u8 = 0x07;
const SIGNATURE: u8 = 0x0a;
const INFO: u8 = 0x11;

/// What the host told the device about itself in M6.
pub struct Outcome {
    pub host_identifier: String,
    pub host_public_key: Vec<u8>,
}

type Tlv = Vec<(u8, Vec<u8>)>;

struct Socket<S> {
    stream: S,
    seq: u64,
}

impl<S: AsyncRead + AsyncWrite + Unpin> Socket<S> {
    async fn send(&mut self, value: Value) -> Result<(), String> {
        let envelope = json!({"message": {"plain": {"_0": value}}, "originatedBy": "host", "sequenceNumber": self.seq});
        self.seq += 1;
        let body = serde_json::to_vec(&envelope).map_err(|e| e.to_string())?;
        let mut frame = b"RPPairing".to_vec();
        frame.extend_from_slice(&(body.len() as u16).to_be_bytes());
        frame.extend_from_slice(&body);
        self.stream.write_all(&frame).await.map_err(|e| format!("send: {e}"))
    }

    async fn recv(&mut self) -> Result<Value, String> {
        let mut head = [0u8; 11];
        self.stream.read_exact(&mut head).await.map_err(|e| format!("recv: {e}"))?;
        if &head[..9] != b"RPPairing" {
            return Err("not an RPPairing frame".into());
        }
        let mut body = vec![0u8; u16::from_be_bytes([head[9], head[10]]) as usize];
        self.stream.read_exact(&mut body).await.map_err(|e| format!("recv: {e}"))?;
        let envelope: Value = serde_json::from_slice(&body).map_err(|e| e.to_string())?;
        envelope.pointer("/message/plain/_0").cloned().ok_or_else(|| format!("no message.plain._0: {envelope}"))
    }

    async fn send_tlv(&mut self, entries: &[(u8, Vec<u8>)], start_new_session: bool) -> Result<(), String> {
        let data = B64.encode(tlv_encode(entries));
        self.send(json!({"event": {"_0": {"pairingData": {"_0": {
            "data": data, "kind": "setupManualPairing", "sendingHost": NAME, "startNewSession": start_new_session
        }}}}})).await
    }

    async fn recv_tlv(&mut self) -> Result<Tlv, String> {
        let message = self.recv().await?;
        let data = message.pointer("/event/_0/pairingData/_0/data").and_then(Value::as_str)
            .ok_or_else(|| format!("not a pairingData event: {message}"))?;
        tlv_decode(&B64.decode(data).map_err(|e| e.to_string())?)
    }
}

/// Pairs with the pairable host at the other end of `stream`, typing `code`
/// when it asks for one.
pub async fn pair<S: AsyncRead + AsyncWrite + Unpin>(stream: S, code: &str) -> Result<Outcome, String> {
    let mut socket = Socket { stream, seq: 0 };
    // Handshake: a device-initiated pairing asks for pair-setup, not verify.
    socket.send(json!({"request": {"_0": {"handshake": {"_0": {
        "hostOptions": {"attemptPairVerify": false}, "wireProtocolVersion": 26
    }}}}})).await?;
    let reply = socket.recv().await?;
    if reply.pointer("/response/_1/handshake/_0/deviceOptions/allowsPairSetup") != Some(&json!(true)) {
        return Err(format!("the host doesn't allow pair-setup: {reply}"));
    }

    // M1, then M2: salt and B.
    socket.send_tlv(&[(METHOD, vec![0]), (STATE, vec![1])], true).await?;
    let m2 = socket.recv_tlv().await?;
    expect_state(&m2, 2)?;
    let (salt, b_pub) = (get(&m2, SALT), get(&m2, PUBLIC_KEY));

    // M3: A and the client proof.
    let srp = SrpClient::<Sha512>::new(&G_3072);
    let a_private = [0x5au8; 32];
    let a_pub = srp.compute_public_ephemeral(&a_private);
    let verifier = srp.process_reply(&a_private, b"Pair-Setup", code.as_bytes(), &salt, &b_pub, false)
        .map_err(|e| format!("SRP: {e:?}"))?;
    socket.send_tlv(&[(STATE, vec![3]), (PUBLIC_KEY, a_pub), (PROOF, verifier.proof().to_vec())], false).await?;

    // M4: the server proof, or a refusal of the code.
    let m4 = socket.recv_tlv().await?;
    if !get(&m4, ERROR).is_empty() {
        return Err("the host refused the code".into());
    }
    expect_state(&m4, 4)?;
    verifier.verify_server(&get(&m4, PROOF)).map_err(|e| format!("server proof: {e:?}"))?;
    let session_key = verifier.key().to_vec();
    let cipher = ChaCha20Poly1305::new(Key::from_slice(&hkdf32(&session_key, b"Pair-Setup-Encrypt-Salt",
                                                               b"Pair-Setup-Encrypt-Info")));

    // M5: this device's identity.
    let device_key = SigningKey::from_bytes(&[7u8; 32]);
    let device_ltpk = device_key.verifying_key().to_bytes();
    let mut signed = hkdf32(&session_key, b"Pair-Setup-Controller-Sign-Salt", b"Pair-Setup-Controller-Sign-Info").to_vec();
    signed.extend_from_slice(UDID.as_bytes());
    signed.extend_from_slice(&device_ltpk);
    let signature = device_key.sign(&signed);
    let info = opack_dict(&[
        ("altIRK", Opack::Data(&ALT_IRK)),
        ("accountID", Opack::Str("FAKE-ACCOUNT-ID")),
        ("model", Opack::Str(MODEL)),
        ("name", Opack::Str(NAME)),
        ("remotepairing_udid", Opack::Str(UDID)),
    ]);
    let identity = tlv_encode(&[
        (IDENTIFIER, UDID.as_bytes().to_vec()),
        (PUBLIC_KEY, device_ltpk.to_vec()),
        (SIGNATURE, signature.to_bytes().to_vec()),
        (INFO, info),
    ]);
    let sealed = cipher.encrypt(Nonce::from_slice(b"\x00\x00\x00\x00PS-Msg05"), Payload { msg: &identity, aad: b"" })
        .map_err(|e| format!("M5 encrypt: {e:?}"))?;
    socket.send_tlv(&[(ENCRYPTED, sealed), (STATE, vec![5])], false).await?;

    // M6: the host's identity, checked as a device checks it.
    let m6 = socket.recv_tlv().await?;
    expect_state(&m6, 6)?;
    let opened = cipher.decrypt(Nonce::from_slice(b"\x00\x00\x00\x00PS-Msg06"),
                                Payload { msg: &get(&m6, ENCRYPTED), aad: b"" })
        .map_err(|e| format!("M6 decrypt: {e:?}"))?;
    let host = tlv_decode(&opened)?;
    let host_identifier = String::from_utf8(get(&host, IDENTIFIER)).map_err(|e| e.to_string())?;
    let host_public_key = get(&host, PUBLIC_KEY);
    let mut signed = hkdf32(&session_key, b"Pair-Setup-Accessory-Sign-Salt", b"Pair-Setup-Accessory-Sign-Info").to_vec();
    signed.extend_from_slice(host_identifier.as_bytes());
    signed.extend_from_slice(&host_public_key);
    let key: [u8; 32] = host_public_key.clone().try_into().map_err(|_| "host key isn't 32 bytes")?;
    let sig: [u8; 64] = get(&host, SIGNATURE).try_into().map_err(|_| "host signature isn't 64 bytes")?;
    VerifyingKey::from_bytes(&key).map_err(|e| e.to_string())?
        .verify(&signed, &Signature::from_bytes(&sig)).map_err(|e| format!("host signature: {e}"))?;
    if get(&host, INFO).is_empty() {
        return Err("M6 carried no host info".into());
    }
    Ok(Outcome { host_identifier, host_public_key })
}

fn expect_state(tlv: &Tlv, state: u8) -> Result<(), String> {
    match get(tlv, STATE).as_slice() {
        [s] if *s == state => Ok(()),
        other => Err(format!("expected state {state}, got {other:?}")),
    }
}

fn hkdf32(ikm: &[u8], salt: &[u8], info: &[u8]) -> [u8; 32] {
    let mut out = [0u8; 32];
    Hkdf::<Sha512>::new(Some(salt), ikm).expand(info, &mut out).expect("32 bytes is a valid HKDF length");
    out
}

/// TLV8: type, length, value; values over 255 bytes go in consecutive entries.
fn tlv_encode(entries: &[(u8, Vec<u8>)]) -> Vec<u8> {
    let mut out = Vec::new();
    for (kind, data) in entries {
        if data.is_empty() {
            out.extend_from_slice(&[*kind, 0]);
        }
        for chunk in data.chunks(255) {
            out.push(*kind);
            out.push(chunk.len() as u8);
            out.extend_from_slice(chunk);
        }
    }
    out
}

fn tlv_decode(bytes: &[u8]) -> Result<Tlv, String> {
    let mut out: Tlv = Vec::new();
    let mut i = 0;
    while i < bytes.len() {
        let (kind, len) = (bytes[i], *bytes.get(i + 1).ok_or("truncated TLV")? as usize);
        let value = bytes.get(i + 2..i + 2 + len).ok_or("truncated TLV value")?;
        out.push((kind, value.to_vec()));
        i += 2 + len;
    }
    Ok(out)
}

/// Every entry of `kind`, joined, as fragments of one value are.
fn get(tlv: &Tlv, kind: u8) -> Vec<u8> {
    tlv.iter().filter(|(k, _)| *k == kind).flat_map(|(_, v)| v.clone()).collect()
}

enum Opack<'a> {
    Str(&'a str),
    Data(&'a [u8]),
}

/// An OPACK dictionary of strings and data, as idevice's encoder writes one.
fn opack_dict(entries: &[(&str, Opack)]) -> Vec<u8> {
    fn sized(out: &mut Vec<u8>, inline: u8, long: u8, bytes: &[u8]) {
        if bytes.len() <= 0x20 {
            out.push(inline + bytes.len() as u8);
        } else {
            out.push(long);
            out.push(bytes.len() as u8);
        }
        out.extend_from_slice(bytes);
    }
    let mut out = vec![0xe0 + entries.len() as u8];
    for (key, value) in entries {
        sized(&mut out, 0x40, 0x61, key.as_bytes());
        match value {
            Opack::Str(s) => sized(&mut out, 0x40, 0x61, s.as_bytes()),
            Opack::Data(d) => sized(&mut out, 0x70, 0x91, d),
        }
    }
    out
}

#[cfg(test)]
mod tests {
    use super::super::host::{PairError, PairableHost};
    use super::super::record::{HostIdentity, PairingRecord};
    use super::*;

    /// siboot's host and a fake iPhone, each on one end of a pipe, the host
    /// making `issued` when the iPhone asks, the iPhone typing `typed`.
    fn pairing(issued: &'static str, typed: &'static str) -> (Result<super::super::record::Peer, PairError>,
                                                               Result<Outcome, String>, HostIdentity) {
        crate::rt::block_on(async move {
            let (ours, theirs) = tokio::io::duplex(64 * 1024);
            let identity = HostIdentity::generate();
            let iphone = crate::rt::spawn(async move { pair(theirs, typed).await });
            let log = |line: String| crate::logf!("test pair: {line}");
            let host = PairableHost::new(ours, &identity, "siboot", &log).accept(|| async { issued.to_string() }).await;
            (host, iphone.await.unwrap(), identity)
        })
    }

    /// The whole pair-setup, and the pairing file it makes: the iPhone's
    /// identity on our side, ours on the iPhone's, and the file's keys as
    /// idevice's RpPairingFile (what SideInstaller reads) reads them.
    #[test]
    fn a_fake_iphone_pairs_with_siboot() {
        let (host, iphone, identity) = pairing("482916", "482916");
        let peer = host.unwrap_or_else(|e| panic!("host: {e}"));
        let iphone = iphone.unwrap();
        assert_eq!(peer.udid, UDID);
        assert_eq!(peer.name, NAME);
        assert_eq!(peer.model, MODEL);
        assert_eq!(peer.alt_irk, ALT_IRK);
        assert_eq!(peer.public_key, SigningKey::from_bytes(&[7u8; 32]).verifying_key().to_bytes());
        assert_eq!(iphone.host_identifier, identity.identifier);
        assert_eq!(iphone.host_public_key, identity.public_key());
        let file: plist::Dictionary = plist::from_bytes(&PairingRecord { host: identity, peer }.to_remote_only_xml()).unwrap();
        let mut keys: Vec<&str> = file.keys().map(String::as_str).collect();
        keys.sort();
        assert_eq!(keys, ["alt_irk", "identifier", "private_key", "public_key"]);
        assert_eq!(file["identifier"].as_string(), Some(iphone.host_identifier.as_str()));
        assert_eq!(file["public_key"].as_data(), Some(&iphone.host_public_key[..]));
        assert_eq!(file["private_key"].as_data().map(<[u8]>::len), Some(32));
    }

    #[test]
    fn a_mistyped_code_is_refused_on_both_sides() {
        let (host, iphone, _) = pairing("482916", "482917");
        assert!(matches!(host, Err(PairError::WrongCode)), "{host:?}");
        assert_eq!(iphone.err().as_deref(), Some("the host refused the code"));
    }
}
