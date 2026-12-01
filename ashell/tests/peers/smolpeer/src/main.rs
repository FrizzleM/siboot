//! A device stand-in for BariStore's Python TCP tests: smoltcp (an
//! independent TCP/IPv6 stack) at fd00::1 listening on port 5000, echoing.
//! Packets in on stdin, out on stdout, each a u32 big-endian length + bytes.
//! args: mtu buffer
use smoltcp::iface::{Config, Interface, SocketSet};
use smoltcp::phy::{Device, DeviceCapabilities, Medium, RxToken, TxToken};
use smoltcp::socket::tcp;
use smoltcp::time::Instant;
use smoltcp::wire::{HardwareAddress, IpAddress, IpCidr, Ipv6Address};
use std::collections::VecDeque;
use std::io::{Read, Write};
use std::sync::mpsc;

struct Dev { rx: VecDeque<Vec<u8>>, tx: Vec<Vec<u8>>, mtu: usize }
struct Rx(Vec<u8>);
struct Tx<'a>(&'a mut Vec<Vec<u8>>);
impl RxToken for Rx { fn consume<R, F: FnOnce(&[u8]) -> R>(self, f: F) -> R { f(&self.0) } }
impl TxToken for Tx<'_> {
    fn consume<R, F: FnOnce(&mut [u8]) -> R>(self, len: usize, f: F) -> R {
        let mut b = vec![0u8; len]; let r = f(&mut b); self.0.push(b); r
    }
}
impl Device for Dev {
    type RxToken<'a> = Rx;
    type TxToken<'a> = Tx<'a>;
    fn receive(&mut self, _: Instant) -> Option<(Rx, Tx<'_>)> { let p = self.rx.pop_front()?; Some((Rx(p), Tx(&mut self.tx))) }
    fn transmit(&mut self, _: Instant) -> Option<Tx<'_>> { Some(Tx(&mut self.tx)) }
    fn capabilities(&self) -> DeviceCapabilities {
        let mut c = DeviceCapabilities::default(); c.medium = Medium::Ip; c.max_transmission_unit = self.mtu; c
    }
}

fn main() {
    let args: Vec<usize> = std::env::args().skip(1).map(|a| a.parse().unwrap()).collect();
    let (mtu, buffer) = (args[0], args[1]);
    let (tx, rx) = mpsc::channel::<Vec<u8>>();
    std::thread::spawn(move || {
        let mut stdin = std::io::stdin().lock();
        loop {
            let mut len = [0u8; 4];
            if stdin.read_exact(&mut len).is_err() { std::process::exit(0); }
            let mut p = vec![0u8; u32::from_be_bytes(len) as usize];
            if stdin.read_exact(&mut p).is_err() { std::process::exit(0); }
            if tx.send(p).is_err() { return; }
        }
    });
    let mut dev = Dev { rx: VecDeque::new(), tx: Vec::new(), mtu };
    let mut iface = Interface::new(Config::new(HardwareAddress::Ip), &mut dev, Instant::now());
    let theirs = Ipv6Address::new(0xfd00, 0, 0, 0, 0, 0, 0, 1);
    iface.update_ip_addrs(|a| { a.push(IpCidr::new(IpAddress::Ipv6(theirs), 64)).unwrap(); });
    let mut socket = tcp::Socket::new(tcp::SocketBuffer::new(vec![0; buffer]), tcp::SocketBuffer::new(vec![0; buffer]));
    socket.listen(5000).unwrap();
    let mut sockets = SocketSet::new(vec![]);
    let handle = sockets.add(socket);
    let mut out = std::io::stdout().lock();
    loop {
        while let Ok(p) = rx.try_recv() { dev.rx.push_back(p); }
        iface.poll(Instant::now(), &mut dev, &mut sockets);
        let s = sockets.get_mut::<tcp::Socket>(handle);
        if s.can_recv() && s.can_send() {
            let mut chunk = vec![0u8; s.send_capacity() - s.send_queue()];
            let n = s.recv_slice(&mut chunk).unwrap();
            s.send_slice(&chunk[..n]).unwrap();
        }
        if !s.is_open() { s.listen(5000).unwrap(); }
        iface.poll(Instant::now(), &mut dev, &mut sockets);
        for p in dev.tx.drain(..) {
            out.write_all(&(p.len() as u32).to_be_bytes()).unwrap();
            out.write_all(&p).unwrap();
        }
        out.flush().unwrap();
        std::thread::sleep(std::time::Duration::from_millis(1));
    }
}
