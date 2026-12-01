// The oracle tests/test_pairing.py and tests/test_apple.py check against: the rootshell build's SRP, SipHash and
// OPACK, copied from ../rootshell/src into main-src/ before the build (README › Tests).
#![allow(dead_code)]
#[path = "../main-src/opack.rs"]
mod opack;
#[path = "../main-src/siphash.rs"]
mod siphash;
#[path = "../main-src/srp.rs"]
mod srp;

fn unhex(s: &str) -> Vec<u8> { (0..s.len()).step_by(2).map(|i| u8::from_str_radix(&s[i..i + 2], 16).unwrap()).collect() }
fn hex(b: &[u8]) -> String { b.iter().map(|x| format!("{x:02x}")).collect() }

fn main() {
    let a: Vec<String> = std::env::args().collect();
    match a[1].as_str() {
        // client SALT B CODE: pair-setup's client (3072-bit, SHA-512, user Pair-Setup): A M1
        "client" => {
            let g = srp::Group::rfc5054_3072_sha512();
            let salt = unhex(&a[2]);
            let x = srp::x_with_user(&g, &salt, b"Pair-Setup", a[4].as_bytes());
            let c = srp::Client::new(&g);
            let s = c.process(b"Pair-Setup", &salt, &unhex(&a[3]), &x).unwrap();
            println!("{} {}", hex(&c.public()), hex(&s.proof));
        }
        // gsclient SALT B USER PASSWORDHEX: GrandSlam's client (2048-bit, SHA-256, x without the user): A M1
        "gsclient" => {
            let g = srp::Group::rfc5054_2048_sha256();
            let salt = unhex(&a[2]);
            let x = srp::x_without_user(&g, &salt, &unhex(&a[5]));
            let c = srp::Client::new(&g);
            let s = c.process(a[4].as_bytes(), &salt, &unhex(&a[3]), &x).unwrap();
            println!("{} {}", hex(&c.public()), hex(&s.proof));
        }
        "siphash" => {
            let k: [u8; 16] = unhex(&a[2]).try_into().unwrap();
            println!("{:016x}", siphash::siphash24(&k, a[3].as_bytes()));
        }
        "opack" => {
            let mut d = plist::Dictionary::new();
            d.insert("altIRK".into(), plist::Value::Data(vec![7; 16]));
            d.insert("btAddr".into(), "11:22:33:44:55:66".into());
            d.insert("count".into(), plist::Value::Integer(300.into()));
            d.insert("small".into(), plist::Value::Integer(3.into()));
            d.insert("flag".into(), plist::Value::Boolean(true));
            d.insert("long".into(), "x".repeat(40).into());
            println!("{}", hex(&opack::encode(&plist::Value::Dictionary(d))));
        }
        _ => panic!("unknown"),
    }
}
